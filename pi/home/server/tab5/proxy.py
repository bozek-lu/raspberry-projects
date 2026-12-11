#!/usr/bin/env python3
"""Pass-through to the Tab5 dashboard (http://tab5.local) so it can be opened from the tailnet.

Listens on :8097 (LAN: http://homepi.local:8097) and is published on the tailnet with
    sudo tailscale serve --bg --https=8446 http://127.0.0.1:8097
The Tab5's page uses relative links, so the live view, taps, buttons and the live camera
(/camera.mjpg, streamed through as it arrives) work through here.
The camera needs no key (only the LAN and the tailnet reach it; the Tab5 turns its screen red while
someone watches and can block it); changing the firmware (/ota) and formatting the SD card need the token.
"""
import socket
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TAB5 = "tab5.local"
PORT = 8097
FORWARD_HEADERS = ("Accept", "Content-Type", "X-Token")

_ip = {"addr": None, "at": 0.0}


def tab5_addr():
	"""tab5.local through mDNS, cached for a minute (a lookup can take a moment)"""
	if not _ip["addr"] or time.time() - _ip["at"] > 60:
		_ip["addr"] = socket.gethostbyname(TAB5)
		_ip["at"] = time.time()
	return _ip["addr"]


class Proxy(BaseHTTPRequestHandler):
	def forward(self, method):
		body = None
		length = int(self.headers.get("Content-Length") or 0)
		if length:
			body = self.rfile.read(length)
		headers = {k: self.headers[k] for k in FORWARD_HEADERS if self.headers.get(k)}
		# who is asking, for the Tab5's camera warning: Tailscale serve already sets X-Forwarded-For
		headers["X-Forwarded-For"] = self.headers.get("X-Forwarded-For") or self.client_address[0]
		try:
			url = f"http://{tab5_addr()}{self.path}"
			req = urllib.request.Request(url, data=body, method=method, headers=headers)
			r = urllib.request.urlopen(req, timeout=30)
		except urllib.error.HTTPError as e:
			return self.reply(e.code, e.headers.get("Content-Type", "text/plain"), e.read())
		except OSError as e:
			_ip["addr"] = None
			return self.reply(502, "text/plain; charset=utf-8", f"Tab5 not reachable: {e}\n".encode())
		with r:
			ctype = r.headers.get("Content-Type", "application/octet-stream")
			if not ctype.startswith("multipart/"):
				return self.reply(r.status, ctype, r.read())
			# Live camera (multipart MJPEG): pass it through as it arrives until the viewer leaves,
			# which closes the stream on the Tab5 too
			self.send_response(r.status)
			self.send_header("Content-Type", ctype)
			self.send_header("Cache-Control", "no-store")
			self.end_headers()
			self.close_connection = True
			try:
				while chunk := r.read1(65536):
					self.wfile.write(chunk)
					self.wfile.flush()
			except OSError:
				pass

	def reply(self, status, ctype, data):
		self.send_response(status)
		self.send_header("Content-Type", ctype)
		self.send_header("Content-Length", str(len(data)))
		self.send_header("Cache-Control", "no-store")
		self.end_headers()
		self.wfile.write(data)

	def do_GET(self):
		self.forward("GET")

	def do_POST(self):
		self.forward("POST")

	def log_message(self, fmt, *args):
		pass


if __name__ == "__main__":
	ThreadingHTTPServer(("0.0.0.0", PORT), Proxy).serve_forever()

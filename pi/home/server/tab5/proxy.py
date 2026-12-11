#!/usr/bin/env python3
"""Pass-through to the Tab5 dashboard (http://tab5.local) so it can be opened from the tailnet.

Listens on :8097 (LAN: http://homepi.local:8097) and is published on the tailnet with
    sudo tailscale serve --bg --https=8446 http://127.0.0.1:8097
The Tab5's page uses relative links, so the live view, taps and buttons work through here.
Changing the firmware (/ota) or formatting the SD card still needs the Tab5's token.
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
		try:
			url = f"http://{tab5_addr()}{self.path}"
			req = urllib.request.Request(url, data=body, method=method, headers=headers)
			with urllib.request.urlopen(req, timeout=30) as r:
				data = r.read()
				status, ctype = r.status, r.headers.get("Content-Type", "application/octet-stream")
		except urllib.error.HTTPError as e:
			data, status, ctype = e.read(), e.code, e.headers.get("Content-Type", "text/plain")
		except OSError as e:
			_ip["addr"] = None
			data, status, ctype = f"Tab5 not reachable: {e}\n".encode(), 502, "text/plain; charset=utf-8"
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

#!/usr/bin/env python3
"""Walkie-talkie between a browser (computer, phone) and the Tab5, relayed by homepi.

  browser  <- WebSocket, HTTPS ->  this relay  <- TCP :8099, LAN ->  Tab5

- One speaker at a time (push to talk on both ends), so the Tab5's speaker never feeds its own microphones.
- The Tab5 opens its microphone only while a finger holds Talk on its screen; nothing here can open it.
- The Tab5 connects to us, and only while it is needed: when a page joins we ask it to (POST /talk/connect),
  and the link closes a minute after the last page left, so it can keep sleeping between Wi-Fi beacons.
- Browsers give a page the microphone only over HTTPS, so there are two addresses:
    tailnet  https://homepi.<tailnet>.ts.net:8447   (tailscale serve -> 127.0.0.1:8098)
    at home  https://homepi.local:8448              (certificate from talk-cert.sh, its CA installed once per device)

Audio everywhere: 16 kHz mono, 16-bit little-endian, about 20 ms per message.
Standard library only, like the other services here. Install: see tab5-talk.service.

Tab5 link, both ways: type (1 byte), length (2 bytes, big-endian), payload.
  Tab5 -> relay: H settings {"off","volume"}   T wants to talk   A audio   E finished   P pong
  relay -> Tab5: S state {"listeners"}   B someone talks (name)   A audio   E finished
                 G go ahead   N no (reason)   P ping
"""
import asyncio
import base64
import hashlib
import json
import logging
import os
import socket
import ssl
import struct
import time
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
PAGE = os.path.join(HERE, "talk.html")
TLS_DIR = os.environ.get("TALK_TLS_DIR", os.path.join(HERE, "tls"))
TAB5 = os.environ.get("TALK_TAB5", "tab5.local")
HTTP_PORT = int(os.environ.get("TALK_HTTP_PORT", 8098))  # loopback only, behind tailscale serve
TLS_PORT = int(os.environ.get("TALK_TLS_PORT", 8448))
TAB5_PORT = int(os.environ.get("TALK_TAB5_PORT", 8099))

SILENT_TALKER = 3       # s without audio: the speaker is gone, free the channel
MAX_TALK = 120          # s in one go
LINGER = 60             # s to keep the Tab5 connected after the last page left
PING_EVERY = 25
BACKLOG = 64 * 1024     # bytes (2 s of audio) waiting for a slow receiver before audio is dropped
MAX_AUDIO = 4096

log = logging.getLogger("talk")


def clean_name(s):
	s = "".join(c for c in str(s) if c.isprintable()).strip()
	return s.encode()[:30].decode(errors="ignore") or "Computer"


class Tab5Link:
	"""The Tab5's TCP connection"""

	def __init__(self, reader, writer):
		self.reader, self.writer = reader, writer
		self.off = False

	def send(self, kind, payload=b""):
		if kind == b"A" and self.writer.transport.get_write_buffer_size() > BACKLOG:
			return
		self.writer.write(kind + struct.pack(">H", len(payload)) + payload)

	async def frames(self):
		while True:
			head = await asyncio.wait_for(self.reader.readexactly(3), PING_EVERY * 3)
			size = struct.unpack(">H", head[1:])[0]
			if size > MAX_AUDIO:
				raise ValueError(f"frame of {size} bytes")
			yield head[:1], await self.reader.readexactly(size) if size else b""


class Page:
	"""One browser page, over a WebSocket (RFC 6455, only what browsers use)"""

	def __init__(self, reader, writer, name):
		self.reader, self.writer, self.name = reader, writer, name

	def _frame(self, opcode, data):
		n = len(data)
		head = bytes([0x80 | opcode])
		head += bytes([n]) if n < 126 else b"\x7e" + struct.pack(">H", n)
		self.writer.write(head + data)

	def send(self, **message):
		self._frame(1, json.dumps(message).encode())

	def audio(self, pcm):
		if self.writer.transport.get_write_buffer_size() <= BACKLOG:
			self._frame(2, pcm)

	def ping(self):
		self._frame(9, b"")

	async def messages(self):
		"""Yields str (text) or bytes (audio) until the page goes away"""
		while True:
			a, b = await asyncio.wait_for(self.reader.readexactly(2), PING_EVERY * 3)
			opcode, size = a & 15, b & 127
			if size == 126:
				size = struct.unpack(">H", await self.reader.readexactly(2))[0]
			if not b & 0x80 or not a & 0x80 or size == 127 or size > 16384:
				return  # unmasked, fragmented or huge: not our page
			mask = await self.reader.readexactly(4)
			data = await self.reader.readexactly(size)
			data = bytes(c ^ mask[i & 3] for i, c in enumerate(data))
			if opcode == 8:
				return
			if opcode == 9:
				self._frame(10, data)
			elif opcode == 1:
				yield data.decode(errors="replace")
			elif opcode == 2:
				yield data


class Channel:
	"""Who is here and who has the word"""

	def __init__(self):
		self.tab5 = None
		self.pages = set()
		self.talker = None      # None, a Page, or the Tab5Link
		self.since = self.last_audio = 0.0
		self.empty_since = time.monotonic()
		self.asked = 0.0
		self.reachable = True

	# ---------- state for everybody ----------

	def tab5_state(self):
		if self.tab5:
			return "dnd" if self.tab5.off else "ready"
		return "connecting" if self.reachable else "offline"

	def announce(self):
		talker = None
		if self.talker:
			talker = "Tab5" if self.talker is self.tab5 else self.talker.name
		for p in self.pages:
			p.send(t="state", tab5=self.tab5_state(), talker=talker, me=p is self.talker, pages=len(self.pages))
		if self.tab5:
			self.tab5.send(b"S", json.dumps({"listeners": len(self.pages)}).encode())

	# ---------- the word ----------

	def take(self, who):
		"""Returns None when granted, else why not"""
		if self.talker is who:
			return None
		if self.talker:
			return "busy"
		if who is self.tab5:
			if not self.pages:
				return "nobody"
		elif not self.tab5:
			return "offline"
		elif self.tab5.off:
			return "dnd"
		self.talker = who
		self.since = self.last_audio = time.monotonic()
		if who is not self.tab5:
			self.tab5.send(b"B", who.name.encode())
		log.info("%s talks", "Tab5" if who is self.tab5 else "a page")
		self.announce()
		return None

	def drop(self, who):
		if who is None or self.talker is not who:
			return
		self.talker = None
		if who is not self.tab5 and self.tab5:
			self.tab5.send(b"E")
		log.info("finished after %.1f s", time.monotonic() - self.since)
		self.announce()

	def audio(self, who, pcm):
		if self.talker is not who or not pcm or len(pcm) > MAX_AUDIO or len(pcm) % 2:
			return
		self.last_audio = time.monotonic()
		if who is self.tab5:
			for p in self.pages:
				p.audio(pcm)
		elif self.tab5:
			self.tab5.send(b"A", pcm)

	# ---------- coming and going ----------

	def join(self, page):
		self.pages.add(page)
		self.asked = 0.0  # ask the Tab5 right away
		self.announce()

	def leave(self, page):
		self.drop(page)
		self.pages.discard(page)
		self.empty_since = time.monotonic()
		self.announce()

	def attach(self, link):
		if self.tab5:
			self.detach(self.tab5)
		self.tab5 = link
		self.reachable = True
		self.empty_since = time.monotonic()

	def detach(self, link):
		if self.tab5 is link:
			self.drop(link)
			if self.talker:  # a page was talking to it
				page, self.talker = self.talker, None
				page.send(t="denied", why="offline")
			self.tab5 = None
			self.asked = 0.0
			self.announce()
		link.writer.close()


channel = Channel()


def ask_tab5():
	req = urllib.request.Request(f"http://{TAB5}/talk/connect", method="POST", data=b"")
	with urllib.request.urlopen(req, timeout=8):
		pass


async def housekeeping():
	last_ping = 0.0
	while True:
		await asyncio.sleep(0.5)
		now = time.monotonic()
		ch = channel
		if ch.talker and (now - ch.last_audio > SILENT_TALKER or now - ch.since > MAX_TALK):
			who = ch.talker
			ch.drop(who)
			if isinstance(who, Page):
				who.send(t="denied", why="timeout")
			elif who is ch.tab5:
				who.send(b"N", b"timeout")
		if now - last_ping > PING_EVERY:
			last_ping = now
			for p in ch.pages:
				p.ping()
			if ch.tab5:
				ch.tab5.send(b"P")
		if ch.tab5 and not ch.pages and not ch.talker and now - ch.empty_since > LINGER:
			log.info("nobody here: letting the Tab5 go")
			ch.detach(ch.tab5)
		if ch.pages and not ch.tab5 and now - ch.asked > 5:
			ch.asked = now
			try:
				await asyncio.to_thread(ask_tab5)
				ok = True
			except Exception as e:
				ok = False
				if ch.reachable:
					log.warning("Tab5 not reachable: %s", e)
			if ok != ch.reachable:
				ch.reachable = ok
				ch.announce()


# ---------- Tab5 ----------

def keepalive(writer):
	sock = writer.get_extra_info("socket")
	if sock:
		sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


def is_tab5(ip):
	try:
		return ip in {a[4][0] for a in socket.getaddrinfo(TAB5, None, socket.AF_INET)}
	except OSError:
		return False


async def tab5_connected(reader, writer):
	ip = writer.get_extra_info("peername")[0]
	# Whoever sits here hears the pages and can talk to them: only the Tab5's own address
	if not await asyncio.to_thread(is_tab5, ip):
		log.warning("refused %s on the Tab5 port", ip)
		writer.close()
		return
	keepalive(writer)
	link = Tab5Link(reader, writer)
	channel.attach(link)
	log.info("Tab5 connected")
	channel.announce()
	try:
		async for kind, data in link.frames():
			if kind == b"A":
				channel.audio(link, data)
			elif kind == b"T":
				why = channel.take(link)
				link.send(b"N", why.encode()) if why else link.send(b"G")
			elif kind == b"E":
				channel.drop(link)
			elif kind == b"H":
				link.off = bool(json.loads(data).get("off"))
				if link.off and isinstance(channel.talker, Page):
					page = channel.talker
					channel.drop(page)
					page.send(t="denied", why="dnd")
				channel.announce()
	except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.TimeoutError) as e:
		log.info("Tab5 link ended: %s", type(e).__name__)
	finally:
		channel.detach(link)


# ---------- browsers ----------

async def page_connected(reader, writer, headers, query):
	# Only our own page: without this any website open in the browser could listen in through it
	origin = urllib.parse.urlsplit(headers.get("origin", "")).netloc
	key = headers.get("sec-websocket-key")
	if not key or not origin or origin != headers.get("host"):
		reply(writer, 403, "text/plain", b"not from this page\n")
		return
	accept = base64.b64encode(hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest())
	writer.write(b"HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
	             b"Sec-WebSocket-Accept: " + accept + b"\r\n\r\n")
	keepalive(writer)
	page = Page(reader, writer, clean_name(query.get("name", [""])[0]))
	channel.join(page)
	try:
		async for msg in page.messages():
			if isinstance(msg, bytes):
				channel.audio(page, msg)
				continue
			kind = json.loads(msg).get("t")
			if kind == "talk":
				why = channel.take(page)
				if why:
					page.send(t="denied", why=why)
			elif kind == "end":
				channel.drop(page)
	except (OSError, ValueError, AttributeError, asyncio.IncompleteReadError, asyncio.TimeoutError):
		pass
	finally:
		channel.leave(page)


def reply(writer, status, ctype, data):
	reason = {200: "OK", 403: "Forbidden", 404: "Not Found"}.get(status, "Error")
	writer.write(f"HTTP/1.1 {status} {reason}\r\nContent-Type: {ctype}\r\nContent-Length: {len(data)}\r\n"
	             "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nX-Frame-Options: DENY\r\n"
	             "Connection: close\r\n\r\n".encode() + data)


def read_file(path):
	with open(path, "rb") as f:
		return f.read()


async def http_connected(reader, writer):
	try:
		head = (await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)).decode("latin-1")
		first, *lines = head.split("\r\n")
		method, target, _ = first.split(" ", 2)
		headers = {k.strip().lower(): v.strip() for k, _, v in (line.partition(":") for line in lines if line)}
		url = urllib.parse.urlsplit(target)
		if method != "GET":
			reply(writer, 404, "text/plain", b"not found\n")
		elif url.path == "/ws":
			await page_connected(reader, writer, headers, urllib.parse.parse_qs(url.query))
		elif url.path == "/":
			reply(writer, 200, "text/html; charset=utf-8", read_file(PAGE))
		elif url.path == "/ca.crt" and os.path.exists(os.path.join(TLS_DIR, "ca.crt")):
			reply(writer, 200, "application/x-x509-ca-cert", read_file(os.path.join(TLS_DIR, "ca.crt")))
		elif url.path == "/state.json":
			state = {"tab5": channel.tab5_state() if channel.pages or channel.tab5 else "idle",
			         "pages": len(channel.pages), "talking": channel.talker is not None}
			reply(writer, 200, "application/json", json.dumps(state).encode())
		else:
			reply(writer, 404, "text/plain", b"not found\n")
		await writer.drain()
	except (OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError):
		pass
	finally:
		writer.close()


async def main():
	servers = [
		await asyncio.start_server(tab5_connected, "0.0.0.0", TAB5_PORT),
		await asyncio.start_server(http_connected, "127.0.0.1", HTTP_PORT),
	]
	crt, key = os.path.join(TLS_DIR, "homepi.crt"), os.path.join(TLS_DIR, "homepi.key")
	if os.path.exists(crt):
		tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
		tls.load_cert_chain(crt, key)
		servers.append(await asyncio.start_server(http_connected, "0.0.0.0", TLS_PORT, ssl=tls))
	else:
		log.warning("no certificate in %s: only the tailnet address works (see talk-cert.sh)", TLS_DIR)
	log.info("listening: tab5 :%d, http 127.0.0.1:%d, https :%d", TAB5_PORT, HTTP_PORT, TLS_PORT)
	async with asyncio.TaskGroup() as tg:
		tg.create_task(housekeeping())
		for s in servers:
			tg.create_task(s.serve_forever())


if __name__ == "__main__":
	logging.basicConfig(level=logging.INFO, format="%(message)s")
	try:
		asyncio.run(main())
	except KeyboardInterrupt:
		pass

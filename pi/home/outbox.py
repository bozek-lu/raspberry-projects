"""Everything Pandora sends, kept for the Tab5 (its Pandora panel, face and speech bubble).

- tele-bot.py's CountingBot calls sent() / changed() for every Bot API call, so the log follows the owner's chat:
  edits change the text, deleted messages go away. What she writes to other people is not kept.
- Others that send with her token: Diun (its webhook) and the backup script post to this server; Uptime Kuma's
  alerts are read from its database (kuma_alerts(), once a minute).
- say() adds a remark meant only for the Tab5 (chatter.py).
- received() is the other way: what was just sent to her, for a bubble on the Tab5. Kept in memory only, for ASKED_FOR.

The messages have the balance, receipts and output of ! commands, so they are not in Homepage's public folder: the
server on :8100 answers only the Tab5's address (and this Pi). Values of the bot's own keys are blanked out.

  GET  /messages.json            the newest PAGE messages, newest first; ?before=<id> for older ones. "asked": what people
                                 sent her in the last ASKED_FOR seconds, oldest first
  GET  /photo/<id>?w=&h=         the photo of a message as raw pixels: "<width> <height>\\n", then RGB565 (little endian)
  POST /sent                     {"text": ...} or Diun's webhook, only from this Pi and its containers
"""
import collections
import contextvars
import fcntl
import io
import ipaddress
import json
import logging
import os
import re
import socket
import sqlite3
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import stickers
import tab5

PORT = 8100
DATA = os.path.expanduser("~/server/tab5")
PATH = os.path.join(DATA, "messages.json")
PHOTOS = os.path.join(DATA, "sent_photos")
KUMA_DB = os.path.expanduser("~/server/uptime-kuma/data/kuma.db")
KEEP = 1000
KEEP_PHOTOS = 60
PAGE = 30
MAX_PHOTO_SIDE = 1280
ASKED_FOR = 120  # s
# Containers reach the Pi from Docker's networks; the LAN is not in this range
CONTAINERS = ipaddress.ip_network("172.16.0.0/12")

# True while she answers something the owner sent or tapped: the Tab5 lists it, but does not pop it up
answering = contextvars.ContextVar("answering", default=False)

# Pictures for messages that Diun, Uptime Kuma and the backup sent past the bot: tele-bot.py sends the stickers
outside = collections.deque(maxlen=5)

# What people sent her lately, for the Tab5's bubble
_asked = collections.deque(maxlen=10)
# Messages without words, as the bubble names them (the Tab5 is in English); the first that fits: a GIF is also a document
ATTACHMENTS = (("photo", "Photo"), ("sticker", "Sticker"), ("animation", "GIF"), ("voice", "Voice message"), ("video_note", "Video message"),
	("video", "Video"), ("audio", "Audio"), ("document", "File"), ("location", "Location"), ("contact", "Contact"), ("dice", "Dice"))

# ⏸ ⏳ ▓ and the like: the Tab5's fonts have none of them, and it drops only emoji by itself
NOT_ON_TAB5 = re.compile("[\u2300-\u23ff\u2500-\u25ff]+\ufe0f? ?")

_lock = threading.RLock()
_poke = None


# ---------- the log ----------

class _Log:
	"""with _Log() as log: change log["items"] (oldest first); saved at the end. Also safe from another process."""

	def __enter__(self):
		_lock.acquire()
		try:
			os.makedirs(DATA, exist_ok=True)
			self.lockfile = open(PATH + ".lock", "w")
			fcntl.flock(self.lockfile, fcntl.LOCK_EX)
			self.data = load()
		except BaseException:
			_lock.release()
			raise
		return self.data

	def __exit__(self, kind, *_):
		try:
			if kind is None:
				self.data["items"] = self.data["items"][-KEEP:]
				fd = os.open(PATH + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
				with os.fdopen(fd, "w") as f:
					json.dump(self.data, f, ensure_ascii=False)
				os.replace(PATH + ".tmp", PATH)
		finally:
			self.lockfile.close()
			_lock.release()


def load():
	try:
		with open(PATH) as f:
			return json.load(f)
	except (FileNotFoundError, ValueError):
		return {"last": 0, "items": []}


def _clean(text):
	"""No keys from ~/.env on the screen, for example after !cat .env"""
	for name, value in os.environ.items():
		if len(value) >= 8 and any(w in name for w in ("TOKEN", "KEY", "PASSWORD", "SECRET")):
			text = text.replace(value, "•••")
	return text.strip()


def _add(kind, text, photo=None, **more):
	with _Log() as log:
		log["last"] += 1
		item = {"id": log["last"], "time": int(time.time()), "kind": kind, "text": _clean(text), **more}
		item["art"] = item.get("art") or stickers.for_words(item["text"])
		if photo:
			try:
				item["photo"] = _keep_photo(item["id"], photo)
			except Exception as e:
				logging.warning(f"Photo not kept for the Tab5: {type(e).__name__}: {e}")
				item["text"] = item["text"] or "(zdjęcie, tylko w Telegramie)"
		log["items"].append(item)
	poke_soon()
	return item


def poke_soon():
	"""Tell the Tab5 to look, once for a burst of messages"""
	global _poke
	with _lock:
		if _poke:
			_poke.cancel()
		_poke = threading.Timer(1.0, tab5.poke)
		_poke.daemon = True
		_poke.start()


def say(text):
	"""A remark that shows only on the Tab5"""
	return _add("remark", text)


def received(message, name=""):
	"""Somebody sent her this (python-telegram-bot's Message); name: who, "" for the owner"""
	words = message.text or message.caption or ""
	kind, label = next(((k, l) for k, l in ATTACHMENTS if getattr(message, k, None)), (None, None))
	if label:
		file = getattr(getattr(message, kind), "file_name", None)
		words = f"{label}{f': {file}' if file else ''}\n{words}"
	if not words:
		return  # not a message: somebody pinned something and the like
	with _lock:
		now = time.time()
		_asked.append({"id": max(int(now * 1000), _asked[-1]["id"] + 1 if _asked else 0), "time": int(now), "from": name,
			"text": NOT_ON_TAB5.sub("", _clean(words))[:500]})
	poke_soon()


def _text_of(message):
	"""The words of a Telegram message (Bot API's JSON: no HTML left in it)"""
	text = message.get("text") or message.get("caption") or ""
	if "dice" in message:
		text = f"Wypadło {message['dice']['value']}."
	if "document" in message:
		text = f"{text}\n[plik] {message['document'].get('file_name', '')}".strip()
	return text


def _to_owner(chat_id):
	return str(chat_id) == os.getenv("TELEGRAM_OWNER_ID", "")


def sent(data, message, art=None):
	"""After a successful send*: message is Telegram's answer, art the picture of its sticker"""
	if not isinstance(message, dict) or not _to_owner(message.get("chat", {}).get("id")):
		return
	photo = getattr(data.get("photo"), "input_file_content", None)
	_add("reply" if answering.get() else "message", _text_of(message), photo, message_id=message["message_id"], art=art)


def changed(endpoint, data, message):
	"""After a successful edit* or deleteMessage"""
	if not _to_owner(data.get("chat_id")):
		return
	with _Log() as log:
		item = next((i for i in reversed(log["items"]) if i.get("message_id") == data.get("message_id")), None)
		if not item:
			return
		if endpoint == "deleteMessage":
			log["items"].remove(item)
		elif isinstance(message, dict):
			item["text"] = _clean(_text_of(message))
	poke_soon()


def page(before=None):
	log = load()
	items = [i for i in log["items"] if before is None or i["id"] < before]
	shown = [{"art": stickers.for_words(i["text"]), **{k: v for k, v in i.items() if k != "message_id"},
		"text": NOT_ON_TAB5.sub("", i["text"])} for i in items[-PAGE:]]
	with _lock:
		asked = [a for a in _asked if time.time() - a["time"] < ASKED_FOR]
	return {"last": log["last"], "more": len(items) > PAGE, "items": shown[::-1], "asked": asked}


# ---------- photos ----------

def _keep_photo(item_id, data):
	from PIL import Image, ImageOps
	os.makedirs(PHOTOS, mode=0o700, exist_ok=True)
	im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
	im.thumbnail((MAX_PHOTO_SIDE, MAX_PHOTO_SIDE))
	im.save(os.path.join(PHOTOS, f"{item_id}.jpg"), quality=88)
	for old in sorted(os.listdir(PHOTOS), key=lambda n: int(n.split(".")[0]))[:-KEEP_PHOTOS]:
		os.remove(os.path.join(PHOTOS, old))
	return list(im.size)


def photo_pixels(item_id, w, h):
	"""The photo fitted into w x h, as the Tab5 draws it. None when it is not kept any more."""
	from PIL import Image
	try:
		im = Image.open(os.path.join(PHOTOS, f"{int(item_id)}.jpg"))
	except FileNotFoundError:
		return None
	im.thumbnail((w, h))
	out = bytearray()
	for r, g, b in im.convert("RGB").getdata():
		v = (r >> 3) << 11 | (g >> 2) << 5 | b >> 3
		out += bytes((v & 255, v >> 8))
	return b"%d %d\n" % im.size + bytes(out)


# ---------- messages sent past the bot ----------

def kuma_alerts():
	"""New alerts of Uptime Kuma, which sends to Telegram by itself: the same changes, from its database"""
	try:
		db = sqlite3.connect(f"file:{KUMA_DB}?mode=ro", uri=True, timeout=5)
	except sqlite3.Error:
		return
	try:
		newest = db.execute("SELECT coalesce(max(id), 0) FROM heartbeat").fetchone()[0]
		with _Log() as log:
			after = log.get("kuma")
			log["kuma"] = newest
		if after is None or after >= newest:  # the first time, or its history was cleared
			return
		rows = db.execute(
			"SELECT h.id, m.id, m.name, h.status, h.msg FROM heartbeat h JOIN monitor m ON m.id = h.monitor_id "
			"WHERE h.important = 1 AND h.status IN (0, 1) AND h.id > ? AND h.id <= ? "
			"AND EXISTS (SELECT 1 FROM monitor_notification n WHERE n.monitor_id = m.id) ORDER BY h.id", (after, newest)).fetchall()
		for hid, mid, name, status, msg in rows:
			if status == 1:  # up is only news after down
				last = db.execute("SELECT status FROM heartbeat WHERE monitor_id = ? AND important = 1 AND id < ? "
					"ORDER BY id DESC LIMIT 1", (mid, hid)).fetchone()
				if not last or last[0] != 0:
					continue
			_add("message", f"{name}: {'znowu działa' if status else 'nie działa'}" + (f"\n{msg}" if msg else ""), source="Uptime Kuma")
			outside.append("love" if status else "alarm")
	finally:
		db.close()


def _from_post(body):
	"""(text, source) of POST /sent: our own {"text"} or Diun's webhook"""
	if "diun_version" in body:
		names = (body.get("metadata") or {}).get("ctn_names", "")
		return f"Aktualizacja: {body.get('image', '?')}" + (f"\nKontener: {names}" if names else ""), "Diun"
	return str(body.get("text", "")), str(body.get("source", ""))


# ---------- server ----------

_tab5_ip = {"ip": None, "at": 0.0}


def _is_tab5(ip):
	"""Is this the Tab5's address now? Looked up again when it does not match, at most every 10 seconds."""
	if ip != _tab5_ip["ip"] and time.time() - _tab5_ip["at"] > 10:
		_tab5_ip["at"] = time.time()
		try:
			_tab5_ip["ip"] = socket.getaddrinfo(urlparse(tab5.TAB5).hostname, 80, socket.AF_INET)[0][4][0]
		except OSError:
			pass
	return ip == _tab5_ip["ip"]


class _Handler(BaseHTTPRequestHandler):
	timeout = 30

	def _answer(self, code, body=b"", kind="text/plain"):
		self.send_response(code)
		self.send_header("Content-Type", kind)
		self.send_header("Content-Length", str(len(body)))
		self.send_header("Cache-Control", "no-store")
		self.end_headers()
		self.wfile.write(body)

	def do_GET(self):
		ip = self.client_address[0]
		if not (ipaddress.ip_address(ip).is_loopback or _is_tab5(ip)):
			return self._answer(403, b"only for the Tab5\n")
		url = urlparse(self.path)
		q = {k: v[0] for k, v in parse_qs(url.query).items()}
		try:
			if url.path == "/messages.json":
				body = json.dumps(page(int(q["before"]) if "before" in q else None), ensure_ascii=False).encode()
				return self._answer(200, body, "application/json")
			if url.path.startswith("/photo/"):
				size = [max(16, min(int(q.get(k, d)), 1280)) for k, d in (("w", 640), ("h", 480))]
				body = photo_pixels(url.path.removeprefix("/photo/"), *size)
				if body:
					return self._answer(200, body, "application/octet-stream")
		except ValueError:
			return self._answer(400)
		self._answer(404)

	def do_POST(self):
		ip = ipaddress.ip_address(self.client_address[0])
		if not (ip.is_loopback or ip in CONTAINERS):
			return self._answer(403)
		try:
			body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 100_000)))
			text, source = _from_post(body)
		except (ValueError, AttributeError):
			return self._answer(400)
		if self.path != "/sent" or not text:
			return self._answer(400)
		item = _add("message", text[:4096], **({"source": source} if source else {}))
		outside.append(item["art"])
		self._answer(200, b"ok\n")

	def log_message(self, *args):
		pass


def serve():
	"""In the background, for as long as the bot runs"""
	server = ThreadingHTTPServer(("0.0.0.0", PORT), _Handler)
	server.daemon_threads = True
	threading.Thread(target=server.serve_forever, name="outbox", daemon=True).start()

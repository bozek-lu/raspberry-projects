"""The owner's message about a render ordered by somebody else: one message per job, edited as the render goes on.

bot_renders.py sends it when the job arrives and every 15 seconds edits the ones that due() returns. Open messages are kept in
render_dane/powiadomienia.json, so they go on after a restart."""
import datetime
import json
import os
import re
import threading
import time
from zoneinfo import ZoneInfo

import render_wake

STUCK = 150  # seconds: the PC has the job, nothing else runs, and it still reports nothing about it
_lock = threading.Lock()


def _path(folder):
	return os.path.join(folder, "powiadomienia.json")


def _load(folder):
	try:
		return json.loads(render_wake.read(_path(folder)) or "{}")
	except ValueError:
		return {}


def _save(folder, data):
	with open(_path(folder) + ".tmp", "w", encoding="utf-8") as f:
		json.dump(data, f, ensure_ascii=False)
	os.replace(_path(folder) + ".tmp", _path(folder))


def add(folder, name, message_id, header, text, now=None):
	"""Follow this message. Returns the message_id of an older one about a job with the same name, which it replaces."""
	with _lock:
		data = _load(folder)
		old = data.get(name)
		data[name] = {"message_id": message_id, "header": header, "shown": text, "since": now or time.time()}
		_save(folder, data)
		return old and old["message_id"]


def film_sent(folder, name, now=None):
	with _lock:
		data = _load(folder)
		if name in data:
			data[name]["sent"] = now or time.time()
			_save(folder, data)


def shown(folder, name, message_id, text, final):
	"""Telegram has this text now. Nothing changes after a final one."""
	with _lock:
		data = _load(folder)
		if name in data and data[name]["message_id"] == message_id:
			if final:
				del data[name]
			else:
				data[name]["shown"] = text
			_save(folder, data)


def due(folder, seen, now=None):
	"""[(name, message_id, new text, final)] for the messages that are out of date"""
	now = now or time.time()
	with _lock:
		data = _load(folder)
		before = json.dumps(data)
		out = []
		for name, entry in data.items():
			line, final = state(folder, name, entry, seen, now)
			text = f"{entry['header']}\n{line}"
			if text != entry["shown"] or final:
				out.append((name, entry["message_id"], text, final))
		if json.dumps(data) != before:
			_save(folder, data)
		return out


def _status(folder, since):
	"""(job, what the PC says about it), only when it said so after `since`"""
	path = os.path.join(folder, "status.txt")
	try:
		if os.path.getmtime(path) < since:
			return None, ""
	except OSError:
		return None, ""
	m = re.match(r"\S+ \S+\s+([\w-]+): (.*)", render_wake.read(path), re.S)
	return (m[1], m[2]) if m else (None, "")


def _minutes(n):
	return f"{n // 60} godz. {n % 60} min" if n >= 60 else f"{max(n, 1)} min"


def state(folder, name, entry, seen, now):
	"""(line, final). Keeps the last progress and the start of a silence in `entry`."""
	if entry.get("sent"):
		at = datetime.datetime.fromtimestamp(entry["sent"], ZoneInfo("Europe/Warsaw"))
		return f"✅ Gotowe o {at:%H:%M}, film wysłany.", True
	exists = lambda *p: os.path.exists(os.path.join(folder, *p))
	if not exists("zlecenia", name + ".json"):
		# The film is written down before the job goes away
		return ("📤 Film gotowy, wysyłam go.", False) if exists("wyniki", name + ".gotowe") else ("🚫 Zlecenie anulowane.", True)

	job, says = _status(folder, entry["since"])
	m = re.match(r"(\d+)/(\d+) klatek(?:.*ok\. (\d+) min)?", says) if job == name else None
	if m:
		done, total = int(m[1]), int(m[2])
		entry["percent"] = done * 100 // max(total, 1)
	at = f" na {entry['percent']}%" if "percent" in entry else ""

	if exists("PAUZA.txt"):
		entry.pop("quiet", None)
		return f"⏸️ Wstrzymane{at}. Wznowisz: /render_wznow", False
	if now - seen > render_wake.AWAKE:
		entry.pop("quiet", None)
		if at:
			return f"💤 Przerwane{at}: komputer śpi albo jest wyłączony. Ruszy dalej, gdy wstanie.", False
		return "💤 Komputer śpi albo jest wyłączony. Spróbuję go obudzić.", False
	if render_wake.paused(folder):
		entry.pop("quiet", None)
		return f"⏸️ Wstrzymane{at} na komputerze (PAUZA.bat).", False
	if m:
		entry.pop("quiet", None)
		bar = "▓" * (entry["percent"] // 10) + "░" * (10 - entry["percent"] // 10)
		left = f", zostało ok. {_minutes(int(m[3]))}" if m[3] else ""
		return f"{bar} {entry['percent']}%\n{done} z {total} klatek{left}\nWstrzymasz: /render_pauza", False
	if job == name and says.startswith("skladam"):
		return "🎞️ Klatki gotowe, składam film.", False
	if job == name and says.startswith("gotowe"):
		return "📤 Film gotowy, odbieram go z komputera.", False
	if job == name and says.startswith("blad"):
		return f"❌ Render się nie udał: {says[5:].strip()[:200] or 'nie wiem czemu'}", False
	if job == name and says.startswith("odrzucone"):
		return "❌ Komputer odrzucił zlecenie: zły podpis.", False

	other, says = _status(folder, now - 180)
	if other and other != name and "klatek" in says and exists("zlecenia", other + ".json"):
		entry.pop("quiet", None)
		return f"⏳ W kolejce, teraz renderuje się {other}.", False
	if now - entry.setdefault("quiet", now) > STUCK:
		return "⚠️ Komputer ma zlecenie, ale render nie rusza. Powód jest w log.txt w folderze RobloxRender.", False
	return "Twój komputer zaraz zacznie. Wstrzymasz: /render_pauza", False

"""Pandora's reminders: for a day (in the morning message) or for a time (Telegram and the Tab5, or the Tab5 alone).

pandora_reminders.json is a list of {"id", "date", "text", "where"}; one with a time also has "at" (Unix time).
"where" is "both" or "tab5" (never sent to Telegram, also left out of the morning message and the Sunday recap).
Once Telegram has it, "fired" is the "at" it was sent for and "message_id" that message, until someone answers.

The Tab5 gets the ones with a time ahead of time in reminders.json (next to status.json) and rings by its own clock,
so a restart of either side loses nothing. poke() tells it to read the file now instead of within 30 seconds.
Its Done and Snooze buttons come back as events (tab5.reminder_answers()). bot_reminders.py runs all of this.
"""
import datetime
import json
import os
import re
import secrets
import threading
import time
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Europe/Warsaw")
PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pandora_reminders.json")
TAB5_OUT = os.path.expanduser("~/server/homepage/public/reminders.json")
CURSOR = os.path.expanduser("~/server/tab5/reminders_state.json")
MORNING = datetime.time(7, 30)  # the morning message; also the time of a Tab5 reminder given only a day
MAX_TEXT = 200
TAB5_ITEMS = 20
LATE = 5 * 60

# The morning message is built in a thread while the bot answers messages
_lock = threading.RLock()


class ReminderError(Exception):
	"""Message for people (Polish, Pandora says it)."""


# ---------- file ----------

def _write(path, data):
	with open(path + ".tmp", "w") as f:
		json.dump(data, f, indent=1, ensure_ascii=False)
	os.replace(path + ".tmp", path)


def _save(items):
	items.sort(key=lambda r: (r["date"], r.get("at", 0)))
	_write(PATH, items)
	publish(items)


def load():
	with _lock:
		try:
			with open(PATH) as f:
				items = json.load(f)
		except FileNotFoundError:
			return []
		old = [r for r in items if "id" not in r]  # from before reminders had a time
		for r in old:
			r.update(id=secrets.token_hex(4), where="both")
		if old:
			_save(items)
		return items


def publish(items=None):
	"""reminders.json for the Tab5: the ones with a time, soonest first"""
	timed = sorted((r for r in (load() if items is None else items) if "at" in r), key=lambda r: r["at"])
	_write(TAB5_OUT, {"updated": time.strftime("%H:%M"), "items": [{"id": r["id"], "at": r["at"], "text": r["text"]} for r in timed[:TAB5_ITEMS]]})


def get(rid):
	return next((r for r in load() if r["id"] == rid), None)


def add(when, text, where="both"):
	"""when: a date (morning message) or a Unix time"""
	r = {"id": secrets.token_hex(4), "text": text, "where": where}
	if isinstance(when, datetime.date):
		r["date"] = when.isoformat()
	else:
		_set_time(r, when)
	if where == "tab5":
		_needs_time(r)
	with _lock:
		_save(load() + [r])
	return r


def _set_time(r, at):
	r["at"] = int(at)
	r["date"] = datetime.datetime.fromtimestamp(at, TZ).date().isoformat()


def _needs_time(r):
	"""The Tab5 has no morning message: a reminder for a day shows there at the time of that message"""
	if "at" not in r:
		r["day_only"] = True
		_set_time(r, _at(datetime.date.fromisoformat(r["date"]), MORNING))


def _change(rid, change):
	"""Apply change(reminder) and save. Returns the reminder, None when it is gone."""
	with _lock:
		items = load()
		r = next((r for r in items if r["id"] == rid), None)
		if r:
			change(r)
			_save(items)
		return r


def set_where(rid, where):
	def change(r):
		r["where"] = where
		if where == "tab5":
			_needs_time(r)
		elif r.pop("day_only", None):
			del r["at"]
	return _change(rid, change)


def snooze(rid, at):
	def change(r):
		_set_time(r, at)
		r.pop("day_only", None)
	return _change(rid, change)


def mark_fired(rid, at, message_id):
	return _change(rid, lambda r: r.update(fired=at, message_id=message_id))


def remove(rid):
	"""Done or deleted. Returns the reminder, None when it was gone already."""
	with _lock:
		items = load()
		r = next((r for r in items if r["id"] == rid), None)
		if r:
			_save([i for i in items if i is not r])
		return r


def due_in_telegram(now=None):
	now = now or time.time()
	return [r for r in load() if r.get("at", now + 1) <= now and r["where"] != "tab5" and r.get("fired") != r["at"]]


def ringing(now=None, within=None):
	"""Reminders whose time has come and nobody has answered; within: only the last so many seconds"""
	now = now or time.time()
	return [r for r in load() if r.get("at", now + 1) <= now and (within is None or now - r["at"] <= within)]


def take_morning(today):
	"""The texts for the morning message, which are then forgotten"""
	with _lock:
		items = load()
		due = [r for r in items if "at" not in r and r["date"] <= today.isoformat()]
		if due:
			_save([r for r in items if r not in due])
		return [r["text"] for r in due]


def tab5_cursor(number=None):
	"""The last Tab5 event looked at (None: none yet); with a number, remember it"""
	if number is None:
		try:
			with open(CURSOR) as f:
				return json.load(f)["last"]
		except (OSError, ValueError, KeyError):
			return None
	_write(CURSOR, {"last": number})
	return number


# ---------- "za 20 minut", "jutro o 9", "w piątek 18:30" ----------

def _at(day, clock):
	return int(datetime.datetime.combine(day, clock, TZ).timestamp())


_WEEKDAYS = ["poniedzia[łl]ek", "wtorek", "[śs]rod[ęe]", "czwartek", "pi[ąa]tek", "sobot[ęe]", "niedziel[ęe]"]
_MINUTES = [
	(r"za\s+(?:pół|pol)\s+godziny\b", lambda m: 30),
	(r"za\s+kwadrans\b", lambda m: 15),
	(r"za\s+(?:półtorej|poltorej)\s+godziny\b", lambda m: 90),
	(r"za\s+godzin[ęe]\b", lambda m: 60),
	(r"za\s+minut[ęe]\b", lambda m: 1),
	(r"za\s+(\d{1,3})\s*(?:h|godz\w*)\b\.?(?:\s*(?:i\s+)?(\d{1,3})\s*(?:min\w*|m)\b\.?)?", lambda m: int(m[1]) * 60 + int(m[2] or 0)),
	(r"za\s+(\d{1,4})\s*(?:min\w*|m)\b\.?", lambda m: int(m[1])),
]
_SHORT = [(r"(\d{1,4})(?:min|m)\b", lambda m: int(m[1])), (r"(\d{1,3})h\b", lambda m: int(m[1]) * 60)]
_CLOCK = [r"(?:o\s+)?(\d{1,2}):(\d{2})\b", r"o\s+(\d{1,2})\.(\d{2})\b", r"o\s+(\d{1,2})\b(?![.:]\d)"]


def _date(s, today):
	"""(date, length) of the day that s starts with, or None"""
	for pattern, days in ((r"dzi(?:siaj|ś|s)\b", 0), (r"jutro\b", 1), (r"pojutrze\b", 2), (r"za\s+tydzie[ńn]\b", 7)):
		m = re.match(pattern, s, re.I)
		if m:
			return today + datetime.timedelta(days=days), m.end()
	m = re.match(r"za\s+(\d{1,3})\s+dni\b", s, re.I)
	if m:
		return today + datetime.timedelta(days=int(m[1])), m.end()
	for i, name in enumerate(_WEEKDAYS):
		m = re.match(rf"we?\s+{name}\b", s, re.I)
		if m:
			return today + datetime.timedelta(days=(i - today.weekday() - 1) % 7 + 1), m.end()
	m = re.match(r"(\d{4})-(\d{2})-(\d{2})\b", s)
	if m:
		year, month, day = (int(x) for x in m.groups())
	else:
		m = re.match(r"(\d{1,2})\.(\d{1,2})(?:\.(\d{4}))?(?![\d.:])", s)
		if not m:
			return None
		day, month, year = int(m[1]), int(m[2]), int(m[3] or 0)
	try:
		date = datetime.date(year or today.year, month, day)
		if not year and date < today:
			date = datetime.date(today.year + 1, month, day)
	except ValueError:
		return None
	return date, m.end()


def _clock(s):
	for pattern in _CLOCK:
		m = re.match(pattern, s, re.I)
		if not m:
			continue
		hour, minute = int(m[1]), int(m[2]) if m.lastindex > 1 else 0
		# "o 2 rzeczach" is not two in the morning
		if hour < 24 and minute < 60 and (m.lastindex > 1 or hour >= 6):
			return datetime.time(hour, minute), m.end()
	return None


def _take_when(s, now, short=False):
	"""Read a time from the start of s. Returns (Unix time, date or None, rest of s); (None, None, s) without one."""
	for pattern, minutes in _MINUTES + (_SHORT if short else []):
		m = re.match(pattern, s, re.I)
		if m:
			return int(now.timestamp()) + 60 * minutes(m), None, s[m.end():]
	day = clock = None
	rest = s
	while True:
		rest = rest.lstrip(" ,")
		found = _clock(rest) if clock is None else None
		if found:
			clock, n = found
		else:
			found = _date(rest, now.date()) if day is None else None
			if found:
				day, n = found
			else:
				m = re.match(r"rano\b", rest, re.I) if day or clock else None
				if not m:
					break
				n = m.end()
		rest = rest[n:]
	if clock is None:
		return None, day, rest if day else s
	if day is None:
		day = now.date()
		if _at(day, clock) <= now.timestamp():
			day += datetime.timedelta(days=1)
	return _at(day, clock), None, rest


def parse(s, now=None, short=False):
	"""(when, text, where) for add(), None when s names no time. The time can come first or last.
	"tab5" at the start, or "tylko (na) tab5" anywhere: only on the Tab5. short: also "20m ...", "2h ..."."""
	now = now or datetime.datetime.now(TZ)
	s = " ".join(s.split())
	where = "both"
	for pattern in (r"^(?:na\s+)?tab5\b[\s:,]*", r"[\s,(]*\btylko\s+(?:na\s+)?tab5\b[\s:,)]*"):
		shorter = re.sub(pattern, " ", s, flags=re.I).strip()
		if shorter != s:
			s, where = shorter, "tab5"
	at, day, text = _take_when(s, now, short)
	if at is None and day is None:
		words = s.split(" ")
		for i in range(max(1, len(words) - 6), len(words)):  # the longest ending that is nothing but a time
			at, day, rest = _take_when(" ".join(words[i:]), now)
			if (at or day) and not rest.strip(" .,!"):
				text = " ".join(words[:i])
				break
			at = day = None
		else:
			return None
	text = re.sub(r"^(?:o tym,?\s+)?(?:żeby|zeby|aby|że)\s+", "", text.strip(" ,:–-"), flags=re.I).strip()
	if not text:
		raise ReminderError("A o czym mam ci przypomnieć? Dopisz to po czasie.")
	if at is not None and at <= now.timestamp():
		raise ReminderError("Ta godzina już minęła. Śpię dużo, ale czasu nie cofam.")
	if day is not None:
		if day < now.date():
			raise ReminderError("Ten dzień już minął. Śpię dużo, ale czasu nie cofam.")
		if day == now.date() and now.time() >= MORNING:
			raise ReminderError("Dzisiejszy poranek już był. Podaj godzinę, np. dziś 18:30.")
	return at if at is not None else day, text[:MAX_TEXT], where


def parse_about(s, about, now=None):
	"""An answer to something already said: "jutro 9:00" or "przypomnij w piątek" reminds of `about`, "przypomnij jutro oddać
	buty" of its own text. None when it does not ask for a reminder."""
	rest = _ASK.sub("", " ".join(s.split()), count=1)
	at, day, left = _take_when(rest, now or datetime.datetime.now(TZ), short=True)
	if (at or day) and not left.strip(" .,!"):
		when, _, where = parse(f"{rest.rstrip(' .,!')} x", now, short=True)  # says no to a time that has passed
		return when, about[:MAX_TEXT], where
	return parse_message(s)


# The start of a plain message that asks for a reminder
_ASK = re.compile(r"^(?:pandor\w*|dor\w+)?[\s,]*przypomnij(?:\s+mi)?\b[\s,:]*", re.I)


def parse_message(s):
	"""parse() for "Przypomnij mi za 20 minut ..."; None when it is something else"""
	m = _ASK.match(s or "")
	return parse(s[m.end():]) if m else None


# ---------- words ----------

def when_text(r, now=None):
	"""dziś o 18:30, jutro rano, 27.12 o 9:00"""
	today = (now or datetime.datetime.now(TZ)).date()
	day = datetime.date.fromisoformat(r["date"])
	name = {0: "dziś", 1: "jutro"}.get((day - today).days, day.strftime("%d.%m") + (f".{day.year}" if day.year != today.year else ""))
	if "at" not in r:
		return f"{name} rano"
	clock = datetime.datetime.fromtimestamp(r["at"], TZ)
	return f"{name} o {clock.hour}:{clock.minute:02d}"


def ring_text(r, now=None):
	late = (now or time.time()) - r["at"] > LATE
	return f"⏰ {r['text']}" + (f"\n(miało być {when_text(r)}, zaspałam)" if late else "")

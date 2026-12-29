"""Pandora's pixel-art stickers (pandora_art/*.webp, made by the tab5 repository's scripts/pandora_art.py), one before
every kind of message she sends. The bot calls before() for each message (CountingBot in tele-bot.py):

- one for each command, and one for whatever she starts herself (several messages in a row share it)
- in a chat one if the last was more than CHAT_GAP ago; after a tap on a button also when the picture is another one
- send() before a message picks the picture by hand; before() then adds none

Silent, and a sticker that fails never holds the message up. The Tab5 shows the same picture beside the message."""
import contextvars
import datetime
import logging
import os
import random
import re
import time
import zlib

import pandora

FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pandora_art")
CHAT_GAP = 600   # s
BURST = 20       # s: messages this close together are one thing
TURN = 300       # s: later than this after the question, she speaks by herself (a job started by a command)
ENDPOINTS = ("sendMessage", "sendPhoto", "sendDocument", "sendAudio", "sendVoice", "sendVideo", "sendAnimation")

COMMANDS = {
	"start": "wave", "help": "book", "whoami": "detective", "users": "lock", "foto": "camera", "remind": "clock", "reminders": "clock",
	"review": "chart", "tydzien": "chart", "rok": "calendar", "lotto": "lotto", "vpn": "lock", "dashboard": "computer",
	"status": "raspberry", "tab5": "tablet", "piano": "piano", "dieta": "chef", "posilki": "chef",
	"maile": "box", "zadania": "computer",
}
# The Polish names of the commands above (the English ones still work)
COMMANDS.update({polish: COMMANDS[english] for polish, english in {
	"pomoc": "help", "moje_id": "whoami", "osoby": "users", "przypomnij": "remind", "przypomnienia": "reminders",
	"kategorie": "review", "panel": "dashboard", "pianino": "piano",
}.items()})
# Taps on buttons, by the start of their data
BUTTONS = {
	"accept": "lock", "reject": "lock", "remove": "lock", "rv": "chart", "rc": "receipt", "rd": "receipt", "ph": "receipt",
	"pn": "piano", "dt": "chef", "rm": "clock", "t5": "camera", "em": "box", "tk": "computer",
}
# The first that fits
WORDS = [(name, re.compile(pattern, re.IGNORECASE)) for name, pattern in (
	("alarm", r"⚠|nie działa|ktoś patrzy|nie odpowiada|awari|błąd kopii"),
	("detective", r"nieznane urządzenie|obwąchał"),
	("grumpy", r"❌|nie mogę|nie umiem"),
	("computer", r"zleca render"),
	("love", r"znowu działa|kocha|dziękuj"),
	("code", r"zaktualizowan|aktualizacj|kontener|\bkod\b|programow"),
	("snow", r"śnieg|śnież"),
	("rain", r"deszcz|parasol|mżaw|ulew"),
	("sun", r"słoneczn|słońce|upał|bezchmurn"),
	("cloud", r"pochmurn|zachmurz|\bmgł"),
	("piano", r"pianin|piosenk|🎹|\bmidi\b|\bnut"),
	("hungry", r"\bmisk|\bkarm|głodn"),
	("chef", r"posił|śniadani|obiad|kolacj|\bdiet|\bjedz|catering"),
	("receipt", r"paragon|paperless"),
	("lotto", r"lotto|losowani|eurojackpot"),
	("chart", r"wydat|budżet"),
	("money", r"\bzł\b|saldo"),
	("camera", r"zdjęci|kamer|aparat"),
	("battery", r"bateri|ładowani"),
	("wifi", r"wi-?fi|internet|router"),
	("clock", r"przypomn|budzik"),
	("party", r"święta|urodzin|wygra"),
	("sleep", r"dobranoc|\bspać|drzem"),
	("robot", r"\bclaude|sztuczn\w+ inteligencj"),
	("tablet", r"tab5"),
	("raspberry", r"homepi|raspberry|serwer|procesor"),
	("wave", r"\bcześć|\bhej\b|dzień dobry"),
)]
ANY = ("sit", "loaf", "love", "box", "stretch", "wave")

_file_ids = {}  # name -> Telegram's id after the first upload
_last = {}      # chat -> (name, when) of the last sticker
_turn = contextvars.ContextVar("turn", default=None)  # the message or tap she is answering


def begin(text, tap=None, file=False):
	"""She starts answering: text of the message, or the data of the button tapped. Returns the token for end()."""
	command = re.match(r"/(\w+)", text or "")
	if tap is not None:
		name = BUTTONS.get(tap.split(":")[0])
	else:
		name = COMMANDS.get(command.group(1)) if command else "code" if (text or "").startswith("!") else None
	return _turn.set({"name": name, "always": bool(command or file) and tap is None, "tap": tap is not None, "at": time.monotonic(), "sent": {}})


def end(token):
	_turn.reset(token)


def _current():
	turn = _turn.get()
	return turn if turn and time.monotonic() - turn["at"] < TURN else None


def _just_sent(chat, within):
	name, at = _last.get(chat, (None, 0))
	return name if name and time.monotonic() - at < within else None


async def send(bot, chat_id, name):
	if not name:
		return
	chat, turn = str(chat_id), _current()
	if turn:
		turn["sent"][chat] = name
	if _just_sent(chat, BURST) == name:
		return
	_last[chat] = (name, time.monotonic())
	try:
		if name in _file_ids:
			await bot.send_sticker(chat_id, _file_ids[name], disable_notification=True)
		else:
			with open(os.path.join(FOLDER, f"{name}.webp"), "rb") as f:
				message = await bot.send_sticker(chat_id, f, disable_notification=True)
			_file_ids[name] = message.sticker.file_id
	except Exception as e:
		_file_ids.pop(name, None)
		logging.warning(f"Sticker {name} not sent: {type(e).__name__}: {e}")


async def before(bot, endpoint, data):
	"""Called before each message goes out. Returns the name of its picture, also when it gets no sticker of its own."""
	if endpoint not in ENDPOINTS or data.get("chat_id") is None:
		return None
	chat, turn = str(data["chat_id"]), _current()
	text = str(data.get("text") or data.get("caption") or "")
	if turn:
		if chat in turn["sent"]:
			return turn["sent"][chat]
		name = turn["sent"][chat] = "grumpy" if text == pandora.NO_ACCESS else turn["name"] or for_words(text)
		last = _just_sent(chat, CHAT_GAP)
		if last and not turn["always"] and not (turn["tap"] and last != name):
			return name
	else:
		name = _just_sent(chat, BURST)
		if name:
			return name
		name = for_words(text)
	await send(bot, data["chat_id"], name)
	return name


def for_words(text):
	"""By what the message is about, else one of the calm ones (the same text always gets the same)"""
	for name, pattern in WORDS:
		if pattern.search(text):
			return name
	return ANY[zlib.crc32(text.encode()) % len(ANY)]


def is_feast(day):
	return (day.month, day.day) in ((12, 24), (12, 25), (12, 26), (12, 31), (1, 1))


def for_morning(text, day=None):
	"""The morning message: its own weather first, then the kind of day"""
	day = day or datetime.date.today()
	if is_feast(day):
		return "party"
	if re.search("śnieg|śnież", text):
		return "snow"
	rain = re.search(r"Deszcz:\D*(\d+)\s*%", text)
	if rain and int(rain.group(1)) >= 60:
		return "rain"
	return random.choice(("code", "hungry", "stretch", "wave") if day.weekday() < 5 else ("hungry", "stretch", "loaf", "box"))


def for_alert(level, text):
	"""Tab5 and homepi alerts: trouble gets the siren, the rest by its words"""
	return "alarm" if level in ("bad", "warn") else for_words(text)

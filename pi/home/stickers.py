"""Pandora's pixel-art stickers for messages she starts herself (pandora_art/*.webp, made by the tab5 repository's
scripts/pandora_art.py). Sent silently just before the text; a sticker that fails never holds the message up."""
import datetime
import logging
import os
import random
import re

FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pandora_art")
_file_ids = {}  # name -> Telegram's id after the first upload
_last_day = {}  # name -> the day it was last sent


async def send(bot, chat_id, name, once_a_day=False):
	today = datetime.date.today()
	if not name or (once_a_day and _last_day.get(name) == today):
		return
	try:
		if name in _file_ids:
			message = await bot.send_sticker(chat_id, _file_ids[name], disable_notification=True)
		else:
			with open(os.path.join(FOLDER, f"{name}.webp"), "rb") as f:
				message = await bot.send_sticker(chat_id, f, disable_notification=True)
			_file_ids[name] = message.sticker.file_id
		_last_day[name] = today
	except Exception as e:
		_file_ids.pop(name, None)
		logging.warning(f"Sticker {name} not sent: {type(e).__name__}: {e}")


def is_feast(day):
	return (day.month, day.day) in ((12, 24), (12, 25), (12, 26), (12, 31), (1, 1))


def for_morning(text, day=None):
	"""The morning message: its own weather first, then the kind of day"""
	day = day or datetime.date.today()
	if is_feast(day):
		return "party"
	rain = re.search(r"Deszcz:\D*(\d+)\s*%", text)
	if rain and int(rain.group(1)) >= 60:
		return "rain"
	return random.choice(("code", "hungry", "stretch", "wave") if day.weekday() < 5 else ("hungry", "stretch", "loaf", "box"))


def for_alert(level, text):
	"""Tab5 and homepi alerts: trouble gets the siren, a new firmware the programmer"""
	if level in ("bad", "warn"):
		return "alarm"
	return "code" if "zaktualizowan" in text else None

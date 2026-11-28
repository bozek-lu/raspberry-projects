"""Catering diet reminders: the morning delivery, then each meal, with a 30-minute snooze.

Pending snoozes are kept in a file, so a bot restart does not lose them.
"""
import datetime
import json
import os
import random
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

TZ = ZoneInfo("Europe/Warsaw")
START = datetime.date(2026, 11, 30)
END = datetime.date(2026, 12, 23)
# date.weekday(): Monday 0 ... Sunday 6. No catering on Sundays.
SKIP_WEEKDAYS = {6}
SNOOZE_MINUTES = 30

# key, time, label, reminder lines (one picked at random), button text for "done"
MEALS = [
	("delivery", datetime.time(7, 45), "Dostawa", [
		"📦 Catering już pod drzwiami (przywożą przed 8). Zabierz go do lodówki, zanim ja go znajdę.",
		"📦 Pod drzwiami stoi torba z jedzeniem. Nie dla mnie, niestety. Zabierz ją do lodówki.",
	], "✅ Odebrane"),
	("breakfast", datetime.time(8, 30), "Śniadanie", [
		"🍳 Śniadanie! Pudełko numer jeden czeka w lodówce.",
		"🍳 Pora na śniadanie. Ja swoje zjadłam o piątej, budząc cię.",
	], "✅ Zjedzone"),
	("lunch", datetime.time(13, 0), "Obiad", [
		"🍲 Obiad! Wyjmij pudełko, odgrzej, zjedz. Okruszki zostaw dla mnie.",
		"🍲 Pora na obiad. Dieta sama się nie zje (mogłabym pomóc).",
	], "✅ Zjedzone"),
	("dinner", datetime.time(18, 30), "Kolacja", [
		"🥗 Kolacja! Ostatnie pudełko na dziś.",
		"🥗 Pora na kolację. Potem możesz mi dać moją.",
	], "✅ Zjedzone"),
]
BY_KEY = {m[0]: m for m in MEALS}

STATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pandora_diet.json")


def now():
	return datetime.datetime.now(TZ)


def active(day):
	return START <= day <= END and day.weekday() not in SKIP_WEEKDAYS


def message(key, snoozed=False):
	_, _, label, lines, _ = BY_KEY[key]
	text = random.choice(lines)
	if snoozed:
		text = f"⏰ Minęło {SNOOZE_MINUTES} minut. {text}"
	return text


def buttons(key, day):
	done = BY_KEY[key][4]
	return InlineKeyboardMarkup([[
		InlineKeyboardButton(done, callback_data=f"dt:done:{key}:{day.isoformat()}"),
		InlineKeyboardButton(f"⏰ Za {SNOOZE_MINUTES} min", callback_data=f"dt:snz:{key}:{day.isoformat()}"),
	]])


def done_text(key):
	_, _, label, _, done = BY_KEY[key]
	return f"{done.split()[0]} {label}: {'odebrana' if key == 'delivery' else 'zjedzone'}. Mrrr."


# --- snoozes that survive a restart ---

def load_snoozes():
	try:
		with open(STATE_PATH) as f:
			return json.load(f).get("snoozed", [])
	except (FileNotFoundError, ValueError):
		return []


def save_snoozes(snoozes):
	with open(STATE_PATH + ".tmp", "w") as f:
		json.dump({"snoozed": snoozes}, f, indent=1)
	os.replace(STATE_PATH + ".tmp", STATE_PATH)


def add_snooze(key, day, at):
	snoozes = [s for s in load_snoozes() if not (s["key"] == key and s["day"] == day.isoformat())]
	snoozes.append({"key": key, "day": day.isoformat(), "at": at.isoformat()})
	save_snoozes(snoozes)


def drop_snooze(key, day):
	save_snoozes([s for s in load_snoozes() if not (s["key"] == key and s["day"] == day.isoformat())])


def schedule_text():
	today = now().date()
	days = [START + datetime.timedelta(d) for d in range((END - START).days + 1)]
	left = [d for d in days if active(d) and d >= today]
	times = "\n".join(f"{t.strftime('%H:%M')} {label}" for _, t, label, _, _ in MEALS)
	if today > END:
		status = "Dieta się skończyła. Wracamy do dzielenia się moją karmą?"
	elif today < START:
		status = f"Startuje {START.strftime('%d.%m')}, koniec {END.strftime('%d.%m')}, bez niedziel ({len(left)} dni)."
	else:
		status = f"Koniec {END.strftime('%d.%m')}, bez niedziel. Zostało dni: {len(left)}."
	return f"🥗 Catering\n{status}\n\n{times}\n\nKażde przypomnienie można odłożyć o {SNOOZE_MINUTES} minut."

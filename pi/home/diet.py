"""Catering diet reminders: the morning delivery, then each meal, with a 30-minute snooze.

Pending snoozes and the meals already eaten are kept in a file, so a bot restart does not lose them. Only the
latest reminder of each meal stays in the chat: a snoozed reminder replaces the one it came from, and "done"
deletes it; /posilki lists the day's meals with what is done.

Dish names come from pandora_diet_menu.json (not in git): {"YYYY-MM-DD": [{"meal": "Obiad", "name", "kcal",
"protein", "fat", "carbs", "thermo"}]}. Dietly.pl has no public API and needs a (Google) login, so the file is a
snapshot taken from a signed-in browser: GET dietly.pl/api/company/customer/order/<id> lists the deliveries,
GET /api/company/general/menus/delivery/<deliveryId>/new gives the meals (both need the header company-id: <caterer>).
A day missing from the file just gets reminders without the dish.
"""
import datetime
import json
import os
import random
from zoneinfo import ZoneInfo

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
# Meal names as the caterer writes them in the Dietly menu
MENU_NAMES = {"breakfast": "Śniadanie", "lunch": "Obiad", "dinner": "Kolacja"}

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_PATH = os.path.join(HERE, "pandora_diet.json")
MENU_PATH = os.path.join(HERE, "pandora_diet_menu.json")


def menu(day):
	try:
		with open(MENU_PATH) as f:
			return json.load(f).get(day.isoformat(), [])
	except (FileNotFoundError, ValueError):
		return []


def dish(key, day):
	return next((m for m in menu(day) if m["meal"] == MENU_NAMES.get(key)), None)


def dish_text(m):
	heat = {"WARM": " · 🔥 do odgrzania", "COLD": " · ❄️ na zimno"}.get(m.get("thermo"), "")
	return (f"🍽️ {m['name']}\n"
		f"{m['kcal']} kcal · B {m['protein']} g · T {m['fat']} g · W {m['carbs']} g{heat}")


def day_menu_text(day):
	meals = menu(day)
	if not meals:
		return ""
	lines = [f"{m['meal']}: {m['name']} ({m['kcal']} kcal)" for m in meals]
	return "\n".join(lines) + f"\nRazem {sum(m['kcal'] for m in meals)} kcal"


def now():
	return datetime.datetime.now(TZ)


def active(day):
	return START <= day <= END and day.weekday() not in SKIP_WEEKDAYS


def message(key, day, snoozed=False):
	_, _, label, lines, _ = BY_KEY[key]
	text = random.choice(lines)
	if snoozed:
		text = f"⏰ Minęło {SNOOZE_MINUTES} minut. {text}"
	if key == "delivery":
		today = day_menu_text(day)
		if today:
			text += f"\n\nDziś w pudełkach:\n{today}"
	else:
		m = dish(key, day)
		if m:
			text += f"\n\n{dish_text(m)}"
	return text


def buttons(key, day):
	# Imported here so pi_status.py (system Python, no telegram package) can use this module
	from telegram import InlineKeyboardButton, InlineKeyboardMarkup
	done = BY_KEY[key][4]
	return InlineKeyboardMarkup([[
		InlineKeyboardButton(done, callback_data=f"dt:done:{key}:{day.isoformat()}"),
		InlineKeyboardButton(f"⏰ Za {SNOOZE_MINUTES} min", callback_data=f"dt:snz:{key}:{day.isoformat()}"),
	]])


def done_text(key):
	_, _, label, _, done = BY_KEY[key]
	return f"{done.split()[0]} {label}: {'odebrana' if key == 'delivery' else 'zjedzone'}. Mrrr."


# --- state that survives a restart: pending snoozes and the meals already eaten ---

def load_state():
	try:
		with open(STATE_PATH) as f:
			state = json.load(f)
	except (FileNotFoundError, ValueError):
		state = {}
	state.setdefault("snoozed", [])
	state.setdefault("done", {})
	return state


def save_state(state):
	# Only the last week of "done" is worth keeping
	cutoff = (now().date() - datetime.timedelta(days=7)).isoformat()
	state["done"] = {d: keys for d, keys in state["done"].items() if d >= cutoff}
	with open(STATE_PATH + ".tmp", "w") as f:
		json.dump(state, f, indent=1)
	os.replace(STATE_PATH + ".tmp", STATE_PATH)


def load_snoozes():
	return load_state()["snoozed"]


def add_snooze(key, day, at, message_id=None):
	state = load_state()
	state["snoozed"] = [s for s in state["snoozed"] if not (s["key"] == key and s["day"] == day.isoformat())]
	state["snoozed"].append({"key": key, "day": day.isoformat(), "at": at.isoformat(), "message_id": message_id})
	save_state(state)


def drop_snooze(key, day):
	state = load_state()
	state["snoozed"] = [s for s in state["snoozed"] if not (s["key"] == key and s["day"] == day.isoformat())]
	save_state(state)


def mark_done(key, day):
	state = load_state()
	keys = state["done"].setdefault(day.isoformat(), [])
	if key not in keys:
		keys.append(key)
	save_state(state)


def done_keys(day):
	return load_state()["done"].get(day.isoformat(), [])


def day_status_text(day):
	"""Every reminder of the day with its dish and whether it is done, snoozed or still waiting."""
	state = load_state()
	done = state["done"].get(day.isoformat(), [])
	snoozed = {s["key"]: s for s in state["snoozed"] if s["day"] == day.isoformat()}
	is_today = day == now().date()
	lines = []
	for key, t, label, _, _ in MEALS:
		extra = ""
		if key in done:
			icon = "✅"
		elif key in snoozed:
			icon = "⏰"
			extra = f" (przypomnę o {datetime.datetime.fromisoformat(snoozed[key]['at']).strftime('%H:%M')})"
		elif is_today and now().time() >= t:
			icon = "⏳"
		else:
			icon = "🕒"
		m = dish(key, day)
		name = f": {m['name']} ({m['kcal']} kcal)" if m else ""
		lines.append(f"{icon} {t.strftime('%H:%M')} {label}{name}{extra}")
	meals = menu(day)
	if meals:
		lines.append(f"Razem {sum(m['kcal'] for m in meals)} kcal")
	else:
		lines.append("(menu jeszcze nieznane)")
	return "\n".join(lines)


def upcoming_day():
	"""Today until its dinner is eaten, then the next catering day; None once the diet is over."""
	today = now().date()
	day = max(today, START)
	while day <= END:
		if active(day) and (day > today or "dinner" not in done_keys(day)):
			return day
		day += datetime.timedelta(days=1)
	return None


def meals_text():
	day = upcoming_day()
	if day is None:
		return "🥗 Dieta się skończyła. Wracamy do dzielenia się moją karmą?"
	when = "Dziś" if day == now().date() else day.strftime("%d.%m")
	return f"🥗 {when}:\n{day_status_text(day)}"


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
	text = f"🥗 Catering\n{status}\n\n{times}\n\nKażde przypomnienie można odłożyć o {SNOOZE_MINUTES} minut. Lista posiłków: /posilki"
	if upcoming_day():
		text += f"\n\n{meals_text()}"
	return text


def dashboard():
	"""Today's and the next catering day's meals for the Tab5 dashboard (diet.json)."""
	state = load_state()
	today = now().date()
	days = []
	day = today
	while len(days) < 2 and day <= END:
		if day == today or active(day):
			days.append(day)
		day += datetime.timedelta(days=1)
	out = []
	for day in days:
		done = state["done"].get(day.isoformat(), [])
		snoozed = {s["key"] for s in state["snoozed"] if s["day"] == day.isoformat()}
		meals = []
		for key, t, label, _, _ in MEALS:
			if key == "delivery":
				continue
			if key in done:
				status = "done"
			elif key in snoozed:
				status = "snoozed"
			elif day == today and now().time() >= t:
				status = "due"
			else:
				status = "later"
			m = dish(key, day) or {}
			meals.append({"meal": label, "time": t.strftime("%H:%M"), "status": status, "name": m.get("name", ""),
				"kcal": m.get("kcal"), "protein": m.get("protein"), "fat": m.get("fat"), "carbs": m.get("carbs"),
				"thermo": m.get("thermo", "")})
		known = [m["kcal"] for m in meals if m["kcal"]]
		out.append({"date": day.strftime("%d.%m"), "today": day == today, "catering": active(day),
			"kcal": sum(known) if known else None, "meals": meals})
	return {"updated": now().strftime("%H:%M"), "end": END.strftime("%d.%m"), "days": out}

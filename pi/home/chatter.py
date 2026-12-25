"""Pandora speaking up by herself on the Tab5 a few times a day: one sentence about something at home right now
(the weather, piano practice, spending, reminders, homepi). Only the Tab5 shows it (outbox.say()), Telegram stays quiet.

tele-bot.py calls tick() every 10 minutes. It speaks between FROM and UNTIL, at most MAX_A_DAY times with MIN_GAP
between, at a random moment; two things do not wait for chance: rain about to start and piano practice just finished.
Claude picks the topic and the words; without Claude she reads out one of the facts.

Try it: python chatter.py (prints the facts and a remark), python chatter.py --say (also shows it on the Tab5).
"""
import datetime
import json
import logging
import os
import random
import sys
import time
from zoneinfo import ZoneInfo

import outbox
import pandora
import reminders
import tab5
import weather
from claude_client import ask_claude

TZ = ZoneInfo("Europe/Warsaw")
STATE = os.path.expanduser("~/server/tab5/chatter.json")
PUBLIC = os.path.expanduser("~/server/homepage/public")
PRACTICE_PATH = os.path.expanduser("~/server/piano/practice.json")
FROM, UNTIL = datetime.time(8, 30), datetime.time(21, 30)
MAX_A_DAY = 5
MIN_GAP = 2 * 3600
CHANCE = 0.15  # per tick once the gap is over: about an hour's wait on average
NEWS_GAP = 20 * 60
MAX_TEXT = 200


def read(path, default):
	try:
		with open(path) as f:
			return json.load(f)
	except (OSError, ValueError):
		return default


def save(state):
	with open(STATE + ".tmp", "w") as f:
		json.dump(state, f, ensure_ascii=False)
	os.replace(STATE + ".tmp", STATE)


# ---------- what she knows ----------

def rain_soon(now):
	"""Dry now, rain likely within 2 hours: the hour it starts"""
	hourly = (weather.forecast() or {}).get("hourly")
	if not hourly:
		return None
	chance = {t[:13]: p or 0 for t, p in zip(hourly["time"], hourly["precipitation_probability"])}
	hour = lambda h: (now + datetime.timedelta(hours=h)).strftime("%Y-%m-%dT%H")
	if chance.get(hour(0), 100) >= 40:
		return None
	return next(((now + datetime.timedelta(hours=h)).strftime("%H:00") for h in (1, 2) if chance.get(hour(h), 0) >= 60), None)


def practice():
	"""Piano sessions from the iPad tutor and the Tab5: [{"ts", "seconds"}], oldest first"""
	return sorted(read(PRACTICE_PATH, []) + (tab5.practice_sessions() or []), key=lambda s: s["ts"])


def facts(now, sessions):
	"""What is worth a word now, as Polish sentences. Never the account balance: anyone in the room can read it."""
	out = []
	today = now.date()
	w = weather.today()
	if w:
		out.append(f"Pogoda dziś: {w['sky']}, {w['min']}–{w['max']} °C, zachód słońca o {w['sunset']}.")
		if w["rain_hours"] and w["rain_hours"][-5:] > now.strftime("%H:%M"):
			out.append(f"Najpewniej popada między {w['rain_hours']}.")
	day = lambda s: datetime.datetime.fromtimestamp(s["ts"], TZ).date()
	minutes = round(sum(s["seconds"] for s in sessions if day(s) == today) / 60)
	if minutes:
		out.append(f"Ćwiczenie na pianinie dzisiaj: {minutes} min.")
	elif sessions:
		out.append(f"Na pianinie nikt nie grał od {(today - day(sessions[-1])).days} dni.")
	money = read(os.path.join(PUBLIC, "finance.json"), {})
	if money.get("last_tx_date", "") >= (today - datetime.timedelta(days=1)).isoformat():
		out.append(f"Ostatni wydatek: {money['last_tx_payee']}, {money['last_tx_amount'].lstrip('-')}.")
	if money.get("month_out"):
		out.append(f"W tym miesiącu wydane {money['month_out']}, w poprzednim {money['last_month_out']}.")
	status = read(os.path.join(PUBLIC, "status.json"), {})
	if status.get("stopped"):
		out.append(f"Na Raspberry Pi nie działa: {', '.join(status['stopped'])}.")
	elif status.get("temp"):
		out.append(f"Raspberry Pi (twój ciepły kamyk) ma {status['temp']} i działa bez problemów.")
	# Reminders meant only for the Tab5 are not sent to Claude, like in the Sunday recap
	for r in reminders.load():
		if r["where"] != "tab5" and "at" in r and time.time() < r["at"] and r["date"] == today.isoformat():
			at = datetime.datetime.fromtimestamp(r["at"], TZ).strftime("%H:%M")
			out.append(f"Przypomnienie na dziś, {at}: {r['text']}.")
	for e in read(os.path.join(PUBLIC, "devices.json"), {}).get("events", []):
		if time.time() - e["ts"] < 3600:
			out.append(f"W domowej sieci {'pojawiło się' if e['event'] == 'arrived' else 'zniknęło'} urządzenie: {e['name']} ({e['at']}).")
			break
	return out


# ---------- the words ----------

def remark(known, said, topic=None):
	ask = (f"Powiedz o tym: {topic}\n" if topic else
		"Co teraz wiesz o domu:\n" + "\n".join(f"- {f}" for f in known) + "\n"
		"Wybierz jedną rzecz albo powiedz coś zupełnie kociego o tej porze dnia.\n")
	if said:
		ask += "To już ostatnio mówiłaś, nie powtarzaj tematu ani żartu:\n" + "\n".join(f"- {s}" for s in said) + "\n"
	text = ask_claude(
		f"Jest {datetime.datetime.now(TZ).strftime('%H:%M')}. Odzywasz się sama z siebie z ekranu Tab5 w salonie. {ask}"
		"Jedno krótkie zdanie, najwyżej 120 znaków, bez emoji, bez cudzysłowów i wstępów. Nie wymyślaj faktów ani liczb.",
		pandora.system_prompt())
	if not text or len(text) > MAX_TEXT:  # Claude is away or rambles
		text = topic or (random.choice(known) if known else None)
	return text


def tick(now=None):
	"""Says something when it is time. Returns the remark or None."""
	now = now or datetime.datetime.now(TZ)
	if not FROM <= now.time() <= UNTIL:
		return None
	state = read(STATE, {})
	today = now.date().isoformat()
	if state.get("day") != today:
		state.update(day=today, count=0, rain=False)
	quiet_for = now.timestamp() - state.get("at", 0)
	if state["count"] >= MAX_A_DAY or quiet_for < NEWS_GAP:
		return None

	try:
		sessions = practice() if tab5.status() else []
	except Exception:
		return None  # nobody would see it
	topic = None
	last = sessions[-1] if sessions else None
	if last and last["ts"] != state.get("practice"):
		ended = now.timestamp() - last["ts"] - last["seconds"]
		if "practice" in state and last["seconds"] >= 120 and ended < 3600:
			topic = f"Człowiek właśnie skończył ćwiczyć na pianinie, {round(last['seconds'] / 60)} min."
		state["practice"] = last["ts"]
	if not topic and not state["rain"]:
		starts = rain_soon(now)
		if starts:
			state["rain"] = True
			topic = f"Teraz sucho, ale około {starts} pewnie zacznie padać."
	save(state)
	if not topic and (quiet_for < MIN_GAP or random.random() > CHANCE):
		return None

	text = remark(facts(now, sessions), state.get("said", []), topic)
	if not text:
		return None
	outbox.say(text)
	state.update(at=now.timestamp(), count=state["count"] + 1, said=(state.get("said", []) + [text])[-6:])
	save(state)
	logging.info("Pandora spoke up on the Tab5")
	return text


if __name__ == "__main__":
	from dotenv import load_dotenv
	load_dotenv()
	known = facts(datetime.datetime.now(TZ), practice())
	print("\n".join(known), "\n")
	words = remark(known, read(STATE, {}).get("said", []))
	print(words)
	if "--say" in sys.argv and words:
		outbox.say(words)
		time.sleep(3)  # the Tab5 is told a second later, in the background

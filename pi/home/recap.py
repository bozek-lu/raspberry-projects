"""Pandora's Sunday recap: the week's spending, piano practice, home and what is coming (tele-bot.py, Sundays
at 18:00 and /tydzien). Numbers come from files other scripts already write; Claude only adds a comment."""
import datetime
import json
import os

import diet
import morning
import pandora
import reminders
import tab5
import vpn
from claude_client import ask_claude

WEEK_PATH = "/home/lbx/server/actual/bank-sync/week.json"
PRACTICE_PATH = "/home/lbx/server/piano/practice.json"
STRANGERS_PATH = "/home/lbx/cache/network_seen_state.json"
WEEK = 7 * 86400
KEY_WARNING_DAYS = 30


def read(path, default):
	try:
		with open(path) as f:
			return json.load(f)
	except (OSError, ValueError):
		return default


def day_month(iso):
	return datetime.date.fromisoformat(iso).strftime("%d.%m")


def money_lines(week, today):
	if not week or week["to"] < (today - datetime.timedelta(days=2)).isoformat():
		return ["💰 Budżet: brak świeżych danych"]
	lines = [
		f"💰 Wydane {day_month(week['from'])}–{day_month(week['to'])}: {week['spent']} (7 dni wcześniej: {week['previous']})",
		f"📈 Najwięcej: {week['top']}",
	]
	if week["biggest"]:
		lines.append(f"🧾 Największy wydatek: {week['biggest']['payee']}, {week['biggest']['amount']}")
	return lines


def minutes_text(seconds):
	minutes = round(seconds / 60)
	return "poniżej minuty" if seconds and not minutes else f"{minutes} min"


def piano_lines(ipad, on_tab5, now):
	sessions = ipad + (on_tab5 or [])
	week = [s["seconds"] for s in sessions if now - WEEK <= s["ts"] <= now]
	before = [s["seconds"] for s in sessions if now - 2 * WEEK <= s["ts"] < now - WEEK]
	if week:
		text = f"🎹 Pianino: {minutes_text(sum(week))}, sesje: {len(week)} (7 dni wcześniej: {minutes_text(sum(before))})"
	else:
		last = max((s["ts"] for s in sessions), default=None)
		text = "🎹 Pianino: w tym tygodniu cisza"
		if last:
			text += f", ostatnio {datetime.datetime.fromtimestamp(last).strftime('%d.%m')}"
	return [text + (" (bez Tab5, nie odpowiada)" if on_tab5 is None else "")]


def home_lines(strangers, tab5_events, now):
	lines = []
	new = [s["mdns"] or s["name"] for s in strangers if now - WEEK <= s["ts"]]
	if new:
		lines.append(f"🚨 Nowe w sieci: {', '.join(new)}")
	crashes = sum(1 for e in tab5_events if e.get("type") == "crash" and now - WEEK <= e.get("time", 0))
	if crashes:
		lines.append(f"💥 Awarie Tab5: {crashes}")
	return lines


def coming_lines(items, bills, today):
	"""Reminders and expected bills for the next 7 days, in date order"""
	end = (today + datetime.timedelta(days=7)).isoformat()
	# Reminders meant only for the Tab5 stay there
	items = [(r["date"], r["text"]) for r in items if r["where"] != "tab5" and today.isoformat() < r["date"] <= end]
	items += [(b["date"], f"zwykle płacisz: {b['payee']}, ok. {b['amount']}") for b in bills if today.isoformat() < b["date"] <= end]
	if today < diet.END <= today + datetime.timedelta(days=7):
		items.append((diet.END.isoformat(), "ostatni dzień cateringu"))
	if not items:
		return ["📌 Najbliższe 7 dni: nic nie mam zapisane"]
	return ["📌 Najbliższe 7 dni:"] + [f"• {day_month(date)}: {text}" for date, text in sorted(items)]


def facts(now=None):
	now = now or datetime.datetime.now()
	today, ts = now.date(), now.timestamp()
	week = read(WEEK_PATH, None)
	lines = money_lines(week, today) + [""]
	lines += piano_lines(read(PRACTICE_PATH, []), tab5.practice_sessions(), ts)
	lines += home_lines(read(STRANGERS_PATH, {}).get("strangers", []), tab5.logged_events(), ts)
	lines += [morning.backup_line()]
	days = vpn.state()["days_left"]
	if days is not None and days < KEY_WARNING_DAYS:
		lines.append(f"🔑 Klucz homepi w Tailscale wygasa za {days} dni: odnów go, inaczej stracisz dostęp spoza domu")
	return "\n".join(lines + [""] + coming_lines(reminders.load(), (week or {}).get("bills", []), today))


def comment(text):
	return ask_claude(
		f"Oto podsumowanie mojego tygodnia:\n{text}\n\nSkomentuj je w najwyżej 2 zdaniach: jedna rzecz, która się "
		"wyróżnia, i jedna mała rzecz na przyszły tydzień. Nie powtarzaj całej listy i nie wymyślaj liczb. "
		"Bez wstępów i moralizowania, zwykły tekst bez Markdownu.",
		pandora.system_prompt(),
	)


def build_message():
	text = facts()
	said = comment(text)
	return "🗓️ Twój tydzień\n\n" + text + (f"\n\n🐾 {said}" if said else "")


if __name__ == "__main__":
	print(facts())

"""The year in review: open from 1 December (the year so far) to 31 January (the whole past year).

stats.sh (hourly) runs this file: it writes year.json next to status.json, which the Tab5 shows as its "in review"
pill and panel. Pandora sends the Polish version on /rok and by herself on 31 December at 18:00. Money comes from
server/actual/bank-sync/year.mjs, the rest from files other scripts keep. Standard library only at import time.
"""
import datetime
import json
import os
import re
import urllib.request

import network_devices
import tab5

MONEY_PATH = "/home/lbx/server/actual/bank-sync/year.json"
PRACTICE_PATH = "/home/lbx/server/piano/practice.json"
SONGS_PATH = "/home/lbx/server/piano/songs/songs.json"
MENU_PATH = "/home/lbx/pandora_diet_menu.json"
OUT = "/home/lbx/server/homepage/public/year.json"
REPOS = ("bozek-lu/raspberry-projects", "bozek-lu/tab5", "bozek-lu/piano-tutor")
MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
MONTHS_PL = ["styczeń", "luty", "marzec", "kwiecień", "maj", "czerwiec", "lipiec", "sierpień", "wrzesień", "październik", "listopad", "grudzień"]


def review_year(today):
	"""The year to show, or None outside the season"""
	return today.year if today.month == 12 else today.year - 1 if today.month == 1 else None


def zl(n):
	return f"{n:,}".replace(",", " ") + " zł"


def load(path, default):
	return network_devices.load(path, default)


def commits(year):
	"""Commits of that year in the public repos, None when GitHub does not answer"""
	total = 0
	for repo in REPOS:
		url = f"https://api.github.com/repos/{repo}/commits?per_page=1&since={year}-01-01T00:00:00Z&until={year}-12-31T23:59:59Z"
		try:
			with urllib.request.urlopen(url, timeout=15) as r:
				# One commit a page: the last page's number is the count
				last = re.search(r'[?&]page=(\d+)[^>]*>; rel="last"', r.headers.get("Link") or "")
				total += int(last.group(1)) if last else len(json.load(r))
		except Exception:
			return None
	return total


def collect(year):
	def in_year(ts):
		return bool(ts) and datetime.datetime.fromtimestamp(ts).year == year

	money = load(MONEY_PATH, None)
	if money and money["year"] != year:
		money = None
	on_tab5 = tab5.practice_sessions()
	sessions = [s for s in load(PRACTICE_PATH, []) + (on_tab5 or []) if in_year(s["ts"])]
	menu = {day: meals for day, meals in load(MENU_PATH, {}).items() if day.startswith(str(year))}
	kcal = [sum(m.get("kcal") or 0 for m in meals) for meals in menu.values()]
	events = [e for e in tab5.logged_events() if in_year(e.get("time"))]
	seen = load(network_devices.SEEN, {}).values()
	return {
		"year": year,
		"money": money,
		"piano_minutes": round(sum(s["seconds"] for s in sessions) / 60),
		"piano_sessions": len(sessions),
		"songs": [s["title"] for s in load(SONGS_PATH, []) if str(s.get("added", "")).startswith(str(year))],
		"catering_days": len(menu),
		"catering_kcal": round(sum(kcal) / len(kcal)) if kcal else 0,
		"new_devices": sum(1 for d in seen if isinstance(d, dict) and in_year(d.get("first"))),
		"tab5_updates": sum(1 for e in events if e.get("type") == "updated"),
		"tab5_crashes": sum(1 for e in events if e.get("type") == "crash"),
		"commits": commits(year),
	}


def month_facts(money):
	"""(average of the finished months, index of the dearest, index of the cheapest); the running month is left out"""
	done = 12 if money["to"].endswith("-12-31") else int(money["to"][5:7]) - 1
	months = money["months"][:done]
	if not months:
		return None
	return round(sum(months) / done), months.index(max(months)), months.index(min(months))


def for_tab5(f):
	"""The panel: a main figure, month bars, and sections of label / value rows"""
	out = {"available": True, "year": f["year"], "title": f"{f['year']} in review", "sections": []}

	def section(title, rows):
		rows = [[a, b] for a, b in rows if b]
		if rows:
			out["sections"].append({"title": title, "rows": rows})

	m = f["money"]
	if m:
		facts = month_facts(m)
		out["value"] = zl(m["spent"])
		out["unit"] = "spent" if m["complete"] else "spent so far"
		out["sub"] = f"{m['payments']} payments" + (f" · {zl(facts[0])} in an average month" if facts else "")
		out["months"] = m["months"]
		if facts:
			section("Months", [
				("Most expensive", f"{MONTHS_EN[facts[1]]}, {zl(m['months'][facts[1]])}"),
				("Cheapest", f"{MONTHS_EN[facts[2]]}, {zl(m['months'][facts[2]])}"),
				("Days without spending", f"{m['free_days']}, at most {m['longest_free_run']} in a row"),
			])
		section("Where the money went", [(c["name"], f"{zl(c['zl'])} · {c['count']} payments") for c in m["categories"][:7]])
		section("Most visited", [(s["name"], f"{s['count']} times · {zl(s['zl'])}") for s in m["shops"]])
		section("Biggest purchases", [(b["name"], f"{zl(b['zl'])} · {b['date'][8:]}.{b['date'][5:7]}") for b in m["biggest"]])
	section("Piano", [
		("Practice", f"{f['piano_minutes']} min in {f['piano_sessions']} sessions" if f["piano_sessions"] else ""),
		("Songs added", str(len(f["songs"])) if f["songs"] else ""),
	])
	section("Home", [
		("Catering", f"{f['catering_days']} days logged, {f['catering_kcal']} kcal on average" if f["catering_days"] else ""),
		("New devices on the network", str(f["new_devices"] or "")),
		("Tab5", f"{f['tab5_updates']} updates, {f['tab5_crashes']} crashes" if f["tab5_updates"] else ""),
		("Commits to homepi, Tab5 and piano", str(f["commits"] or "")),
	])
	return out


def in_polish(f):
	m = f["money"]
	lines = [f"🎆 Twój rok {f['year']}" + ("" if m and m["complete"] else " (na razie)")]
	if m:
		lines += ["", f"💰 Wydane: {zl(m['spent'])}, płatności: {m['payments']}"]
		facts = month_facts(m)
		if facts:
			lines += [
				f"📅 Średnio {zl(facts[0])} miesięcznie. Najdroższy {MONTHS_PL[facts[1]]} ({zl(m['months'][facts[1]])}), najtańszy {MONTHS_PL[facts[2]]} ({zl(m['months'][facts[2]])})",
			]
		lines += [f"🧘 Dni bez wydatków: {m['free_days']}, najdłużej z rzędu: {m['longest_free_run']}"]
		lines += ["", "📈 Na co poszło:"] + [f"• {c['name']}: {zl(c['zl'])}" for c in m["categories"][:7]]
		lines += ["", "🏪 Najczęściej:"] + [f"• {s['name']}: {s['count']} razy, {zl(s['zl'])}" for s in m["shops"]]
		lines += ["", "🧾 Największe zakupy:"] + [f"• {b['name']}: {zl(b['zl'])} ({b['date'][8:]}.{b['date'][5:7]})" for b in m["biggest"]]
	lines.append("")
	if f["piano_sessions"] or f["songs"]:
		lines.append(f"🎹 Pianino: {f['piano_minutes']} min, sesje: {f['piano_sessions']}, nowe piosenki: {len(f['songs'])}")
	if f["catering_days"]:
		lines.append(f"🍱 Catering: {f['catering_days']} zapisanych dni, średnio {f['catering_kcal']} kcal")
	if f["tab5_updates"]:
		lines.append(f"🖥️ Tab5: aktualizacje {f['tab5_updates']}, awarie {f['tab5_crashes']}")
	if f["commits"]:
		lines.append(f"🛠️ Commity do homepi, Tab5 i pianina: {f['commits']}")
	return "\n".join(lines)


def message(today=None):
	"""For Telegram; the comment is Claude's, as Pandora"""
	year = review_year(today or datetime.date.today())
	if year is None:
		return "🎆 Podsumowanie roku otwieram 1 grudnia i zamykam z końcem stycznia. Do tego czasu śpię."
	import pandora
	from claude_client import ask_claude
	text = in_polish(collect(year))
	said = ask_claude(
		f"Oto podsumowanie mojego roku:\n{text}\n\nNapisz o nim najwyżej 3 zdania: co się wyróżnia, co jest zabawne i "
		"czego mi życzysz na następny rok. Nie powtarzaj listy i nie wymyślaj liczb. Bez wstępów i moralizowania, "
		"zwykły tekst bez Markdownu.",
		pandora.system_prompt(),
	)
	return text + (f"\n\n🐾 {said}" if said else "")


def write(today=None):
	year = review_year(today or datetime.date.today())
	network_devices.save(OUT, for_tab5(collect(year)) if year else {"available": False})


if __name__ == "__main__":
	write()

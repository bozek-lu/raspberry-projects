import datetime
import json
import os

import bot_stats
import claude_limits
import pi_status
import pandora
import reminders
import weather
from claude_client import ask_claude

FINANCE_PATH = "/home/lbx/server/homepage/public/finance.json"
SPENDING_PATH = "/home/lbx/server/actual/bank-sync/spending.json"
BACKUP_STATUS_PATH = "/home/lbx/backup_status.json"
# Not worth suggesting cuts in: family, fixed bills and money moved to Revolut
NO_CUT_CATEGORIES = {"Family & friends", "Housing fees", "Energy, internet & phone", "Health & insurance", "Bank fees", "Revolut", "Uncategorized"}


def tip():
	today = datetime.date.today().strftime("%A, %d %B %Y")
	return ask_claude(
		f"Dziś jest {today}. Napisz jedną krótką (max 3 zdania) ciekawostkę, praktyczną poradę "
		"albo pomysł na dziś. Za każdym razem inny temat: technika, nauka, zdrowie, jedzenie, "
		"historia tego dnia, Raspberry Pi. Bez wstępów, zwykły tekst bez Markdownu.",
		pandora.system_prompt(),
	)


def budget():
	# Numbers from Actual Budget, written by ~/server/actual/bank-sync/stats.sh after the 6:30 bank sync
	try:
		with open(FINANCE_PATH) as f:
			b = json.load(f)
	except (FileNotFoundError, ValueError):
		return None
	text = (
		f"💰 Budżet (konto osobiste) w tym miesiącu: wydane {b['month_out']}, wpływy {b['month_in']}, odłożone {b['month_saved']}"
		f"\n📉 Poprzedni miesiąc: wydane {b['last_month_out']} · średnio {b['avg_out_3m']}/mies."
		f"\n🏦 Saldo: {b['balance']}"
		f"\n📈 Najwięcej: {b['top_month']}"
	)
	if b["uncategorized"] != "0":
		text += f"\n🏷️ Bez kategorii: {b['uncategorized']}"
	return text


def savings_tip():
	try:
		with open(SPENDING_PATH) as f:
			spending = json.load(f)
	except (FileNotFoundError, ValueError):
		return None
	spending["categories"] = [c for c in spending["categories"] if c["category"] not in NO_CUT_CATEGORIES]
	today = datetime.date.today().strftime("%A, %d %B %Y")
	return ask_claude(
		f"Dziś jest {today}. Oto moje wydatki z konta osobistego w złotych (ten miesiąc do dziś, poprzedni miesiąc, "
		f"średnia z 3 pełnych miesięcy, najwięksi odbiorcy z 4 miesięcy):\n{json.dumps(spending, ensure_ascii=False)}\n\n"
		"Zaproponuj JEDNĄ konkretną rzecz, na której mogę zaoszczędzić, z kwotą miesięcznie (oszczędności najlepiej wydać na lepsze jedzenie dla ciebie, możesz to zasugerować). Wybieraj codziennie inny "
		"temat: kategorię rosnącą względem średniej, powtarzające się małe wydatki, subskrypcje, dostawy jedzenia, loterię. "
		"Nigdy nie proponuj rezygnacji z narzędzi ani subskrypcji AI (Claude, T3 Chat, ChatGPT i podobnych). "
		"Max 2 zdania, bez wstępów i bez moralizowania, zwykły tekst bez Markdownu. Nazwy kategorii po polsku.",
		pandora.system_prompt(),
	)


def backup_line():
	# Written by ~/backup/backup.sh after every run; a stale file means the timer stopped firing
	try:
		with open(BACKUP_STATUS_PATH) as f:
			status = json.load(f)
		age = datetime.datetime.now().timestamp() - os.path.getmtime(BACKUP_STATUS_PATH)
	except (OSError, ValueError):
		return "⚠️ Backup: brak informacji o ostatnim backupie"
	if not status.get("ok"):
		return f"⚠️ Backup nie wyszedł ({status.get('time')}): {str(status.get('message')).replace('failed at line', 'linia')}"
	if age > 30 * 3600:
		return f"⚠️ Backup: ostatni udany {status.get('time')}, ponad dobę temu"
	return f"💾 Backup: ok {status.get('time')} ({status.get('message')})"


def build_message():
	today = datetime.date.today()
	lines = [pandora.greeting(), "", weather.message()]
	due = reminders.take_morning(today)
	if due:
		lines += ["", "📌 Miałam ci przypomnieć:"] + [f"• {text}" for text in due]
	idea = tip()
	if idea:
		lines += ["", f"💡 {idea}"]
	s = pi_status.in_polish(pi_status.status())
	pi = f"🍓 Mój ciepły kamyk (Pi): {s['temp']}, zasilanie {s['power']}, kontenery {s['containers']}"
	if s["stopped"]:
		pi += f" (zatrzymane: {', '.join(s['stopped'])})"
	calls, tokens, cost = bot_stats.claude_usage(today - datetime.timedelta(days=1))
	tokens = f"{tokens:,}".replace(",", " ")
	usage = f"🤖 Claude wczoraj: {calls} zapytań, {tokens} tokenów (≈${cost:.2f} w cenach API)"
	limits = claude_limits.summary(claude_limits.POLISH_DAYS)
	if limits["claude_week_left"] != "-":
		usage += (
			f"\n📊 Limit tygodniowy: zostało {limits['claude_week_left']} (reset {limits['claude_week_reset']}), "
			f"sesja: zostało {limits['claude_5h_left']}"
			f"\n💻 Claude na Macu: dziś {limits['claude_mac_today']}, 30 dni {limits['claude_mac_30d']}"
		)
	money = budget()
	if money:
		lines += ["", money]
		cut = savings_tip()
		if cut:
			lines.append(f"✂️ {cut}")
	lines += ["", pi, backup_line(), usage, "", f"🏠 Panel (Tailscale): {pi_status.base_url()}"]
	return "\n".join(lines)

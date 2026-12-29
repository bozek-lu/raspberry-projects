"""Lotto tickets bought on lotto.pl, read from the emails it sends after each order, and checked after each draw.

The owner's mail forwards everything from lotto.pl to Pandora's own mailbox. mails.py gives each new one to take(), which
saves the tickets in it. bot_mails.py calls tick() every 10 minutes: it checks the draws that are over and returns what
Pandora should say. Only Lotto and Lotto Plus can be checked; an order for another game is reported once.

State (pandora_lotto_tickets.json, only on the Pi):
  tickets   {ticket number: {game, plus, quick_pick, bought, price, sets, dates, added, results: {date: result}}}
  wins      {mail key: {amount, game, draw, credited}}     what Lotto says it paid out
  unread    {mail key: game}                               orders that cannot be checked
  to_send   [{text, tab5, won, silent}]                    kept until Telegram has them
"""
import datetime
import email
import email.policy
import email.utils
import hashlib
import html
import json
import logging
import math
import os
import re

import lotto

STATE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pandora_lotto_tickets.json")
SENDER_DOMAIN = "lotto.pl"
GAMES = (("Lotto", "Lotto"), ("LottoPlus", "Plus"))
DRAW_DAYS = (1, 3, 5)                       # Tuesday, Thursday, Saturday
DRAW_TIME = datetime.time(22, 0)
WAIT_FOR_PRIZES = datetime.timedelta(hours=1)  # then the result goes out without the amount
GIVE_UP = datetime.timedelta(days=3)


# ---------- state ----------

def load():
	try:
		with open(STATE) as f:
			state = json.load(f)
	except FileNotFoundError:
		state = {}
	for key, empty in (("tickets", {}), ("wins", {}), ("unread", {}), ("to_send", [])):
		state.setdefault(key, empty)
	return state


def save(state):
	with open(os.open(STATE + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
		json.dump(state, f, ensure_ascii=False, indent=1)
	os.replace(STATE + ".tmp", STATE)


# ---------- the emails ----------

def lotto_messages(raw):
	"""The messages from lotto.pl in one mail: itself, or the ones attached to it (forwarded by hand)"""
	outer = email.message_from_bytes(raw.encode(), policy=email.policy.default)
	for m in [outer] + [p.get_content() for p in outer.walk() if p.get_content_type() == "message/rfc822"]:
		sender = email.utils.parseaddr(str(m["from"] or ""))[1].lower()
		if sender.rpartition("@")[2] == SENDER_DOMAIN:
			yield m


def text_of(message):
	part = message.get_body(("html", "plain"))
	if part is None:
		return ""
	text = part.get_content()
	if part.get_content_type() == "text/html":
		text = re.sub(r"(?is)<(style|script|head)\b.*?</\1>", " ", text)
		text = re.sub(r"(?i)<(br|/?p|/?t[dr]|/?div)\b[^>]*>", "\n", text)
		text = html.unescape(re.sub(r"<[^>]+>", "", text))
	lines = (re.sub(r"[\s\u200b]+", " ", line).strip() for line in text.split("\n"))
	return "\n".join(line for line in lines if line)


def _date(text):
	return datetime.datetime.strptime(text, "%d-%m-%Y").date()


def _amount(text):
	return float(re.sub(r"\s", "", text).replace(",", "."))


def _field(text, label):
	found = re.search(rf"^{label}\s*:\s*(.*)$", text, re.MULTILINE)
	return found.group(1).strip() if found else ""


def draw_dates(first, count):
	dates, day = [], first
	while len(dates) < count:
		if day == first or day.weekday() in DRAW_DAYS:
			dates.append(day)
		day += datetime.timedelta(days=1)
	return dates


def parse_order(text):
	"""(ticket number, ticket) from an order email. Raises ValueError when it is not a Lotto ticket as we know it."""
	number, game = _field(text, "Numer kuponu"), _field(text, "Nazwa gry")
	if game != "Lotto" or not number:
		raise ValueError(f"cannot check {game or 'this order'}")
	sets = [sorted(int(n) for n in row.split(",")) for row in re.findall(r"^\d+:\s*(\d+(?:\s*,\s*\d+)+)$", text, re.MULTILINE)]
	if not sets or any(len(set(s)) != len(s) or len(s) < 6 or s[0] < 1 or s[-1] > 49 for s in sets):
		raise ValueError("unexpected numbers")
	# A system bet (7 or more numbers in a set) counts as several bets
	if int(_field(text, "Liczba zakładów")) not in (len(sets), sum(math.comb(len(s), 6) for s in sets)):
		raise ValueError("some numbers are missing")
	days = sorted({_date(d) for line in re.findall(r"^Dat[ay].*losowa.*$", text, re.MULTILINE) for d in re.findall(r"\d\d-\d\d-\d{4}", line)})
	count = int(_field(text, "Liczba losowań"))
	dates = days if len(days) == count else draw_dates(days[0], count)
	bought = re.search(r"zakupu z dnia (\d\d-\d\d-\d{4})", text)
	return number, {
		"game": game, "plus": _field(text, "Plus") == "Tak", "quick_pick": _field(text, "Chybił trafił") == "Tak",
		"bought": _date(bought.group(1)).isoformat() if bought else None, "price": _amount(_field(text, "Opłata za kupon")),
		"sets": sets, "dates": [d.isoformat() for d in dates], "results": {},
	}


def parse_win(text):
	"""What a "you won" email says, or None"""
	amount = re.search(r"wygranej w wysokości\s+([\d\s.,]+?)\s*zł", text)
	draw = re.search(r"losowanie odbyło się\s+(\d\d-\d\d-\d{4})", text)
	if not amount or not draw:
		return None
	game = re.search(r"w grze\s+([^\n!]+)", text)
	credited = re.search(r"Konta Gracza\s+(\d\d-\d\d-\d{4})", text)
	return {
		"amount": _amount(amount.group(1)), "game": game.group(1).strip() if game else "Lotto",
		"draw": _date(draw.group(1)).isoformat(), "credited": _date((credited or draw).group(1)).isoformat(),
	}


def read_mails(state, mails, now):
	today = now.date()
	for mail in mails:
		for message in lotto_messages(mail["raw"]):
			text = text_of(message)
			key = hashlib.sha256(str(message["message-id"] or text).strip().encode()).hexdigest()[:16]
			if key in state["unread"] or key in state["wins"]:
				continue
			win = parse_win(text)
			if win:
				state["wins"][key] = win
				if win["credited"] >= (today - datetime.timedelta(days=1)).isoformat():
					say(state, f"💸 Lotto przelało ci {zl(win['amount'])} za losowanie {day_month(win['draw'])} ({win['game']}). Miska czeka.", won=True)
				continue
			if not _field(text, "Numer kuponu") and not _field(text, "Nazwa gry"):
				continue  # news and offers
			try:
				number, ticket = parse_order(text)
			except (ValueError, IndexError) as e:
				game = _field(text, "Nazwa gry") or "?"
				logging.warning(f"Lotto order not read ({game}): {e}")
				state["unread"][key] = game
				why = "ale e-mail wygląda inaczej niż zwykle i nie umiem go odczytać" if game == "Lotto" else "ale umiem sprawdzać tylko Lotto i Lotto Plus"
				say(state, f"🎟️ Mam e-mail o twoim kuponie ({game}), {why}. Ten sprawdź sam.", silent=True)
				continue
			if number in state["tickets"]:
				continue
			state["tickets"][number] = {**ticket, "added": now.isoformat(timespec="seconds")}
			if ticket["dates"][-1] >= today.isoformat():
				say(state, f"🎟️ Mam twój kupon: {describe(ticket)}, {zl(ticket['price'])}. Sprawdzę po losowaniu.", silent=True)


# ---------- the draws ----------

def fetch_draw(day):
	"""{"Lotto": [numbers], "LottoPlus": [numbers]} and the prizes; ({}, {}) while there are no results"""
	found = lotto._get("draw-results/by-date-per-game", gameType="Lotto", drawDate=day, index=1, size=10, sort="drawDate", order="DESC")
	items = [i for i in found["items"] if i["results"] and lotto._local(i["drawDate"]).date().isoformat() == day]
	if not items:
		return {}, {}
	numbers = {i["gameType"]: sorted(i["results"][0]["resultsJson"]) for i in items if i["results"][0]["resultsJson"]}
	try:
		won = lotto.prizes(items[0]["drawSystemId"])
	except Exception as e:
		logging.warning(f"Lotto prizes for {day}: {type(e).__name__}: {e}")
		won = {}
	return numbers, won


def prize_of(size, hits, prizes):
	"""What a set of `size` numbers wins with that many hits: (zł, is every amount known). A system bet is all its sixes."""
	total, known = 0, True
	for h in range(3, min(hits, 6) + 1):
		bets = math.comb(hits, h) * math.comb(size - hits, 6 - h)
		if bets:
			total += bets * prizes.get(h, 0)
			known = known and prizes.get(h, 0) > 0
	return total, known


def check(ticket, numbers, prizes):
	"""One draw: {"numbers", "sets": [{"Lotto": hits, "LottoPlus": hits}], "won", "known"}"""
	games = [g for g, _ in GAMES if g in numbers and (g == "Lotto" or ticket["plus"])]
	result = {"numbers": {g: numbers[g] for g in games}, "sets": [], "won": 0, "known": True}
	for mine in ticket["sets"]:
		hits = {g: sorted(set(mine) & set(numbers[g])) for g in games}
		result["sets"].append(hits)
		for g in games:
			won, known = prize_of(len(mine), len(hits[g]), prizes.get(g, {}))
			result["won"] = round(result["won"] + won, 2)
			result["known"] = result["known"] and known
	return result


def check_draws(state, now):
	"""Fills in the results of draws that are over. A ticket added after its draw is checked without a message."""
	waiting = {}
	for ticket in state["tickets"].values():
		for day in ticket["dates"]:
			drawn = datetime.datetime.combine(datetime.date.fromisoformat(day), DRAW_TIME, lotto.WARSAW)
			result = ticket["results"].get(day)
			if now > drawn and (result is None or not result["known"] and now < drawn + GIVE_UP):
				waiting.setdefault((day, drawn), []).append(ticket)
	for (day, drawn), tickets in sorted(waiting.items(), key=lambda w: w[0][0]):
		try:
			numbers, prizes = fetch_draw(day)
		except Exception as e:
			logging.warning(f"Lotto draw {day}: {type(e).__name__}: {e}")
			continue
		late = now > drawn + GIVE_UP
		if "Lotto" not in numbers or ("LottoPlus" not in numbers and any(t["plus"] for t in tickets)):
			if not late:
				continue
			if "Lotto" not in numbers:
				# No such draw, or the API does not go back that far: do not ask for ever
				for t in tickets:
					t["results"].setdefault(day, {"numbers": {}, "sets": [], "won": 0, "known": True})
				continue
		new = []
		for t in tickets:
			result = check(t, numbers, prizes)
			if not result["known"] and now < drawn + WAIT_FOR_PRIZES:
				continue
			if day not in t["results"] and datetime.datetime.fromisoformat(t["added"]) < drawn:
				new.append((t, result))
			if late:
				result["known"] = True
			t["results"][day] = result
		if new:
			total = sum(r["won"] for _, r in new)
			wins = any(len(h) > 2 for _, r in new for s in r["sets"] for h in s.values())
			say(state, draw_text(day, new), won=wins, tab5=f"Lotto {day_month(day)}: you won {zl(total) if total else 'something, amount not known yet'}" if wins else None)


# ---------- words ----------

def say(state, text, won=False, silent=False, tab5=None):
	state["to_send"].append({"text": text, "won": won, "silent": silent, "tab5": tab5})


def zl(value):
	return f"{value:,.2f}".replace(",", " ").replace(".", ",").removesuffix(",00") + " zł"


def day_month(iso):
	return datetime.date.fromisoformat(iso).strftime("%d.%m")


def weekday(iso, english=False):
	day = datetime.date.fromisoformat(iso)
	return f"{(lotto.WEEKDAYS_ENGLISH if english else lotto.WEEKDAYS)[day.weekday()]} {day.strftime('%d.%m')}"


def bets(n):
	return f"{n} " + ("zakład" if n == 1 else "zakłady" if n % 10 in (2, 3, 4) and n % 100 not in (12, 13, 14) else "zakładów")


def describe(ticket, dates=None):
	dates = dates or ticket["dates"]
	when = weekday(dates[0]) + (f" – {weekday(dates[-1])}, losowania: {len(dates)}" if len(dates) > 1 else "")
	return f"Lotto{' + Plus' if ticket['plus'] else ''} na {when}, {bets(len(ticket['sets']))}"


def result_lines(ticket, result):
	"""The best of each game, then every set that won"""
	if not result["numbers"]:
		return ["🎟️ Nie znalazłam wyników tego losowania."]
	best = [f"{label} {max(len(s[g]) for s in result['sets'])}/6" for g, label in GAMES if g in result["numbers"]]
	lines = [f"🎟️ Twój kupon ({bets(len(ticket['sets']))}), najlepsze trafienie: {', '.join(best)}"]
	for i, (mine, hits) in enumerate(zip(ticket["sets"], result["sets"]), 1):
		good = [f"{label} {len(hits[g])}/6 [{lotto._fmt(hits[g])}]" for g, label in GAMES if len(hits.get(g, [])) > 2]
		if good:
			lines.append(f"• zestaw {i} ({lotto._fmt(mine)}): {', '.join(good)}")
	if len(lines) > 1:
		if result["won"]:
			lines.append(f"🎉 Mrrr, wygrałeś {zl(result['won'])}{'' if result['known'] else ' albo więcej, nie znam jeszcze wszystkich kwot'}!")
		else:
			lines.append("🎉 Mrrr, coś wygrałeś! Kwoty jeszcze nie ma.")
	return lines


def draw_text(day, checked):
	numbers = {}
	for _, result in checked:
		numbers.update(result["numbers"])
	lines = [f"🎱 {label} {day_month(day)}: {lotto._fmt(numbers[g])}" for g, label in GAMES if g in numbers]
	for ticket, result in checked:
		lines += result_lines(ticket, result)
	if not any(len(h) > 2 for _, r in checked for s in r["sets"] for h in s.values()):
		lines.append("Nic z tego. Mówiłam, żeby kupić karmę.")
	return "\n".join(lines)


# ---------- for /lotto, the Homepage tile, the Tab5 and chat ----------

def active(state=None, now=None):
	"""[(ticket, draws still to come)], the nearest first"""
	now = now or datetime.datetime.now(lotto.WARSAW)
	found = []
	for ticket in (state or load())["tickets"].values():
		left = [d for d in ticket["dates"] if d not in ticket["results"] and d >= (now.date() - datetime.timedelta(days=1)).isoformat()]
		if left:
			found.append((ticket, left))
	return sorted(found, key=lambda f: f[1][0])


def of_draw(day, state=None):
	"""[(ticket, result)] of a draw that has been checked"""
	return [(t, t["results"][day]) for t in (state or load())["tickets"].values() if day in t["results"]]


def message_lines(last_draw):
	"""For /lotto: how my tickets did in the last draw, and the numbers that are waiting for the next one"""
	state, lines = load(), []
	for ticket, result in of_draw(last_draw, state):
		lines += result_lines(ticket, result)
	for ticket, left in active(state):
		lines.append(f"🎟️ W grze: {describe(ticket, left)}")
		lines += [f"{i}. {lotto._fmt(s)}" for i, s in enumerate(ticket["sets"], 1)]
	return lines


def tile_sets():
	"""The "My numbers" row of the Homepage tile and the Tab5 (English), None without tickets in play"""
	parts = []
	for ticket, left in active():
		n = len(ticket["sets"])
		more = f" and {len(left) - 1} more" if len(left) > 1 else ""
		parts.append(f"{n} set{'s' if n > 1 else ''} for {weekday(left[0], True)}{more}{' + Plus' if ticket['plus'] else ''}")
	return "; ".join(parts) or None


def for_chat():
	"""What Pandora can look up when asked (home_data.py). Sums are done here, not by Claude."""
	state, year = load(), str(datetime.date.today().year)
	tickets = sorted(state["tickets"].values(), key=lambda t: t["dates"][-1], reverse=True)
	this_year = [t for t in tickets if (t["bought"] or t["dates"][0]).startswith(year)]
	return {
		"tickets": [{
			"game": "Lotto + Plus" if t["plus"] else "Lotto", "bought": t["bought"], "price_zl": t["price"], "random_numbers": t["quick_pick"],
			"draws": t["dates"], "sets": t["sets"],
			"results": {d: {"drawn": r["numbers"], "best_hits": {g: max(len(s[g]) for s in r["sets"]) for g in r["numbers"]},
				"won_zl": r["won"], "all_amounts_known": r["known"]} for d, r in t["results"].items()},
		} for t in tickets[:10]],
		"this_year": {
			"tickets": len(this_year), "cost_zl": round(sum(t["price"] for t in this_year), 2),
			"won_zl": round(sum(r["won"] for t in this_year for r in t["results"].values()), 2),
			"note": "Only tickets whose order email reached Pandora's mailbox (since 25 December 2026, plus older ones forwarded by hand).",
		},
		"paid_out_by_lotto": sorted(state["wins"].values(), key=lambda w: w["draw"], reverse=True)[:10],
	}


# ---------- the job ----------

def knows(letter):
	"""Is it an order or a payout? Anything else from lotto.pl is sorted like any other email (mails.py)."""
	text = text_of(letter)
	return bool(_field(text, "Numer kuponu") or _field(text, "Nazwa gry") or parse_win(text))


def take(mail, now=None):
	"""One email from lotto.pl, {"raw"}"""
	state = load()
	read_mails(state, [mail], now or datetime.datetime.now(lotto.WARSAW))
	save(state)


def tick(now=None):
	"""Finished draws. Returns what is waiting to be sent; call sent() for each one that went out."""
	now = now or datetime.datetime.now(lotto.WARSAW)
	state = load()
	before = json.dumps(state, sort_keys=True)
	check_draws(state, now)
	if json.dumps(state, sort_keys=True) != before:
		save(state)
	return state["to_send"]


def sent(item):
	state = load()
	if item in state["to_send"]:
		state["to_send"].remove(item)
		save(state)

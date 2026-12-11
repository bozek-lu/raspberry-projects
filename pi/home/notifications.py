"""Notifications worth showing on the Tab5 (its Alerts pill and panel) for 24 hours.

Pandora's watcher (tele-bot.py, every minute) adds them; they also go to Telegram. The Tab5 reads
notifications.json next to status.json: {"updated", "items": [{"time", "when", "level", "text"}]},
newest first. Levels: info, warn, bad. Ongoing Pi trouble (stopped containers, undervoltage) is listed
as long as it lasts, marked "now".
"""
import json
import os
import time

STATE = os.path.expanduser("~/server/tab5/notifications_state.json")
OUT = os.path.expanduser("~/server/homepage/public/notifications.json")
KEEP_SECONDS = 24 * 3600


def _load():
	try:
		with open(STATE) as f:
			return json.load(f)
	except (FileNotFoundError, ValueError):
		return {"items": [], "conditions": []}


def _save(state):
	os.makedirs(os.path.dirname(STATE), exist_ok=True)
	with open(STATE + ".tmp", "w") as f:
		json.dump(state, f, ensure_ascii=False)
	os.replace(STATE + ".tmp", STATE)


def add(level, text, at=None):
	"""Remember one notification (English: the Tab5 shows it) and rewrite notifications.json."""
	state = _load()
	state["items"].append({"time": int(at or time.time()), "level": level, "text": text})
	_save(state)
	write(state)


def set_conditions(conditions):
	"""Ongoing trouble, [(level, text)]. Returns the ones that are new since the last call."""
	state = _load()
	old = {c["text"] for c in state.get("conditions", [])}
	state["conditions"] = [{"level": lv, "text": tx} for lv, tx in conditions]
	_save(state)
	write(state)
	return [(lv, tx) for lv, tx in conditions if tx not in old]


def write(state=None):
	state = state or _load()
	now = time.time()
	state["items"] = [i for i in state["items"] if now - i["time"] < KEEP_SECONDS]
	items = [{"time": int(now), "when": "now", **c} for c in state.get("conditions", [])]
	for i in sorted(state["items"], key=lambda i: i["time"], reverse=True):
		items.append({**i, "when": time.strftime("%H:%M", time.localtime(i["time"]))})
	out = {"updated": time.strftime("%H:%M"), "items": items[:20]}
	with open(OUT + ".tmp", "w") as f:
		json.dump(out, f, ensure_ascii=False)
	os.replace(OUT + ".tmp", OUT)

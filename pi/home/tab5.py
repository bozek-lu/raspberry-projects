"""The Tab5 dashboard (firmware: github.com/bozek-lu/tab5) as seen from homepi.

- watch(): once a minute from Pandora: reads the Tab5's event log (GET /events.json?after=N, kept on its SD
  card, so nothing is lost while one of them was away), keeps a copy in ~/server/tab5/events.jsonl and
  returns what is worth an alert (Telegram + the Tab5's Alerts panel).
- photo(): one 1600x1200 photo from the Tab5's front camera for /foto; refused while the camera is locked
  on the Tab5. Kept in ~/server/tab5/photos.
- update_check() / update(): the official build is the GitHub release "firmware-latest" (built by GitHub
  Actions from every push). The Tab5 downloads it itself over HTTPS (POST /update); homepi only decides
  when: at night if the release is newer than what runs, or on /tab5 update.
"""
import datetime
import json
import os
import re
import time
import urllib.error
import urllib.request

TAB5 = "http://tab5.local"
REPO = "bozek-lu/tab5"
RELEASE_VERSION = f"https://github.com/{REPO}/releases/download/firmware-latest/version.txt"
DATA = os.path.expanduser("~/server/tab5")
STATE = os.path.join(DATA, "watch_state.json")
EVENTS_LOG = os.path.join(DATA, "events.jsonl")
PHOTOS = os.path.join(DATA, "photos")
OFFLINE_ALERT_AFTER = 10 * 60


class Tab5Error(Exception):
	"""Message for people (Polish, Pandora says it)."""


def _get(path, timeout=10, headers=None):
	req = urllib.request.Request(TAB5 + path, headers=headers or {})
	with urllib.request.urlopen(req, timeout=timeout) as r:
		return r.read()


def status():
	return json.loads(_get("/status.json"))


def camera_state(st):
	if st.get("camera_blocked"):
		return "locked"
	return "on (someone is watching)" if st.get("camera_live") else "unlocked"


# ---------- events and alerts ----------

def _load_state():
	try:
		with open(STATE) as f:
			return json.load(f)
	except (FileNotFoundError, ValueError):
		return {}


def _save_state(state):
	os.makedirs(DATA, exist_ok=True)
	with open(STATE + ".tmp", "w") as f:
		json.dump(state, f)
	os.replace(STATE + ".tmp", STATE)


# The Tab5 answers in English; Pandora passes it on in Polish
_POLISH = [(re.compile(pattern), polish) for pattern, polish in (
	(r"^already updating$", "Aktualizacja już trwa."),
	(r"^an update was tried less than 5 minutes ago$", "Próba była niecałe 5 minut temu, poczekaj chwilę."),
	(r"^updating from .*", "Instaluję najnowszą wersję z GitHuba."),
	(r"^no memory$", "Tab5 nie ma teraz wolnej pamięci."),
	(r"^Battery low: ", "słaba bateria: "),
	(r"\babout (\d+) min left", r"zostało ok. \1 min"),
	(r"^Firmware (\S+) \(was (\S+)\)$", r"wersja \1 (wcześniej \2)"),
	(r"^Update failed: ", ""),
	(r"^Went back to (\S+): ", r"wrócił do wersji \1: "),
	(r"^The screen froze, restarting$", "ekran się zawiesił"),
	(r"^Started \((.*)\), firmware (\S+)$", r"\1, wersja \2"),
	(r"\bcrash\b", "błąd programu"),
	(r"\bpower (dip|glitch)\b", "spadek napięcia"),
	(r" after (.+?) up\b", r" po \1 pracy"),
	(r"^Charging (\d+%)", r"\1, ładuje się"),
	(r"\balmost full\b", "prawie pełna"),
	(r"\bfull in ", "pełna za "),
	(r"(\d+%) in ", r"\1 za "),
	(r"\bon power\b", "podłączony do prądu"),
	(r"^No battery$", "brak"),
)]


def in_polish(text):
	for pattern, polish in _POLISH:
		text = pattern.sub(polish, text)
	return text


def _alert_for(event):
	"""(level, English text for the Tab5, Polish text for Telegram), or None when not worth one."""
	kind, text = event.get("type", ""), event.get("text", "")
	if kind == "camera_on":
		if text.endswith("Pandora (homepi)"):
			return None  # Pandora's own /foto
		who = text.removeprefix("Camera on: ")
		return ("bad", f"Camera watched: {who}", f"📷 Ktoś patrzy przez kamerę Tab5: {who}")
	if kind == "camera_unlocked":
		return ("warn", "Camera unlocked on the Tab5", "🔓 Kamera Tab5 odblokowana (na urządzeniu).")
	if kind == "camera_locked":
		return ("info", "Camera locked on the Tab5", None)
	if kind == "battery_low":
		return ("warn", text, f"🔋 Tab5: {in_polish(text)}")
	if kind == "talk_call":
		return ("info", "Someone called from the Tab5", "📣 Ktoś woła z Tab5. Otwórz „Talk to the Tab5” na homepi, żeby odpowiedzieć.")
	if kind == "crash":
		return ("warn", "Tab5 restarted after a crash", f"💥 Tab5 wstał po awarii ({in_polish(text)}).")
	if kind == "updated":
		return ("info", text, f"✅ Tab5 zaktualizowany: {in_polish(text)}")
	if kind == "update_failed":
		return ("warn", text, f"⚠️ Tab5: aktualizacja nie wyszła ({in_polish(text)}).")
	return None


def watch():
	"""Poll the Tab5. Returns [(level, english, polish_or_None)] to announce."""
	state = _load_state()
	now = time.time()
	alerts = []
	try:
		st = status()
	except Exception:
		since = state.setdefault("offline_since", now)
		if now - since > OFFLINE_ALERT_AFTER and not state.get("offline_alerted"):
			state["offline_alerted"] = True
			when = time.strftime("%H:%M", time.localtime(since))
			alerts.append(("bad", f"Tab5 offline since {when}", f"📴 Tab5 nie odpowiada od {when}."))
		_save_state(state)
		return alerts
	if state.pop("offline_alerted", None):
		alerts.append(("info", "Tab5 back online", "📶 Tab5 znowu działa."))
	state.pop("offline_since", None)

	last_seen = state.get("last_seq")
	newest = int(st.get("events_last", 0))
	if last_seen is None or newest < last_seen:
		last_seen = 0 if last_seen is not None else newest  # first run: no storm of old events
	if newest > last_seen:
		events = json.loads(_get(f"/events.json?after={last_seen}")).get("events", [])
		os.makedirs(DATA, exist_ok=True)
		with open(EVENTS_LOG, "a") as f:
			for e in events:
				f.write(json.dumps(e, ensure_ascii=False) + "\n")
				alert = _alert_for(e)
				if alert:
					alerts.append(alert)
		last_seen = max([last_seen] + [int(e["seq"]) for e in events])
	state["last_seq"] = last_seen
	_save_state(state)
	return alerts


def logged_events():
	"""Every event kept in EVENTS_LOG, oldest first"""
	try:
		with open(EVENTS_LOG) as f:
			return [json.loads(line) for line in f if line.strip()]
	except (OSError, ValueError):
		return []


# ---------- reminders (reminders.py) ----------

def poke():
	"""Tell the Tab5 to read reminders.json now. False when it does not answer (it reads the file by itself later)."""
	try:
		with urllib.request.urlopen(urllib.request.Request(TAB5 + "/refresh", method="POST", data=b""), timeout=6):
			return True
	except urllib.error.HTTPError:
		return True  # firmware without /refresh: it reads the file every 30 s
	except Exception:
		return False


def reminder_answers(after):
	"""What was tapped on the Tab5's reminder card since event number after (None: start from now).
	Returns (newest event number, [(reminder id, minutes to snooze or 0 for done, Unix time)])."""
	data = json.loads(_get(f"/events.json?after={0xFFFFFFFF if after is None else after}"))
	last = int(data.get("last", 0))
	if after is not None and last < after:  # its counter started over
		return last, []
	answers = []
	for e in data.get("events", []):
		if e.get("type") in ("reminder_done", "reminder_snooze"):
			rid, _, minutes = e.get("text", "").partition(" ")
			answers.append((rid, int(minutes) if minutes.isdigit() else 0, e.get("time") or time.time()))
	return last, answers


# ---------- piano practice on its SD card ----------

def practice_sessions():
	"""[{"ts", "seconds"}] played on the Tab5, or None when it does not answer"""
	try:
		raw = _get("/sd/piano/sessions.jsonl").decode()
	except urllib.error.HTTPError as e:
		return [] if e.code == 404 else None  # 404: never practised there
	except Exception:
		return None
	sessions = []
	for line in raw.splitlines():
		try:
			s = json.loads(line)
			sessions.append({"ts": s["start"], "seconds": s["seconds"]})
		except (ValueError, KeyError):
			pass
	return sessions


# ---------- camera ----------

def photo():
	"""One photo as JPEG bytes, saved in ~/server/tab5/photos. Raises Tab5Error."""
	try:
		data = _get("/camera.jpg", timeout=30, headers={"X-Viewer": "Pandora"})
	except urllib.error.HTTPError as e:
		if e.code == 403:
			raise Tab5Error("🔒 Kamera Tab5 jest zablokowana. Odblokować można tylko na samym Tab5.") from e
		if e.code == 409:
			raise Tab5Error("Ktoś właśnie ogląda kamerę Tab5, spróbuj za chwilę.") from e
		raise Tab5Error(f"Tab5 nie zrobił zdjęcia (HTTP {e.code}).") from e
	except Exception as e:
		raise Tab5Error("📴 Tab5 nie odpowiada.") from e
	os.makedirs(PHOTOS, exist_ok=True)
	path = os.path.join(PHOTOS, datetime.datetime.now().strftime("tab5-%Y%m%d-%H%M%S.jpg"))
	with open(path, "wb") as f:
		f.write(data)
	return path


# ---------- firmware updates ----------

def release_version():
	"""Short commit of the firmware-latest release, or None (no release yet / GitHub unreachable)."""
	try:
		with urllib.request.urlopen(RELEASE_VERSION, timeout=20) as r:
			return r.read().decode().strip()[:12] or None
	except Exception:
		return None


def is_newer(running, release):
	"""True when the release has commits the running firmware lacks, False when not, None when unknown
	(a local build with changes, or a commit GitHub does not have)."""
	if not running or not release:
		return None
	if running == release:
		return False
	if running.endswith("-dirty") or running == "unknown":
		return None
	url = f"https://api.github.com/repos/{REPO}/compare/{running}...{release}"
	try:
		with urllib.request.urlopen(urllib.request.Request(url, headers={"Accept": "application/vnd.github+json"}), timeout=20) as r:
			return json.load(r).get("status") == "ahead"
	except Exception:
		return None


def update_check():
	"""(running, release, newer) with newer as in is_newer()."""
	running = status().get("version", "")
	release = release_version()
	return running, release, is_newer(running, release)


def update():
	"""Ask the Tab5 to install the release. Returns its answer, in Polish."""
	req = urllib.request.Request(TAB5 + "/update", method="POST", data=b"")
	try:
		with urllib.request.urlopen(req, timeout=15) as r:
			return in_polish(r.read().decode().strip())
	except urllib.error.HTTPError as e:
		return in_polish(e.read().decode().strip()) or f"HTTP {e.code}"

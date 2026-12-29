"""Tasks that Pandora leaves for a computer (Mac or PC), where Claude Code works on them.

They start from an email (bot_mails.py, the 💻 button or a reply to it). Two kinds:
  teach   change Pandora's code so that she handles such emails by herself; the computer makes a git branch, nothing is
          pushed or installed until someone has looked at it
  do      something once with this one email; the answer comes back as text

tools/pandora-tasks.py runs on the computer and calls this file over ssh (the commands at the end). A computer says hello
every 30 s while it watches, so the buttons can show which one is online.

State (pandora_tasks.json, only on the Pi):
  tasks      [{id, created, kind, text, by_owner, mail, about, computer, status, by, tries, branch, result, message_id, told}]
             status: draft (being set up in Telegram), waiting, working, done, failed
             computer: a name, ANY or MYSELF (the owner does it by hand, no computer takes it)
  computers  {name: {system, seen, busy}}
"""
import base64
import contextlib
import fcntl
import json
import os
import re
import secrets
import sys
import time

PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pandora_tasks.json")
ANY, MYSELF = "*", "-"
KINDS = {"teach": "🛠️ Nauka", "do": "📝 Jednorazowo"}
STATUS = {"draft": "✏️ szkic", "waiting": "⏳ czeka", "working": "⚙️ w toku", "done": "✅ gotowe", "failed": "❌ nie wyszło"}
ONLINE = 120              # s since the last hello
LOST = 15 * 60            # s without a hello before another computer may take over what this one was doing
MAX_TRIES = 2             # a task that a computer dropped this many times is given up
KEEP_DRAFT = 24 * 3600
KEEP_DONE = 60 * 24 * 3600
KEEP_COMPUTER = 60 * 24 * 3600
MAX_TEXT = 1000
MAX_RESULT = 3000


# ---------- state ----------

def load():
	try:
		with open(PATH) as f:
			return json.load(f)
	except FileNotFoundError:
		return {"tasks": [], "computers": {}}


@contextlib.contextmanager
def _state():
	"""with _state() as state: change it. The bot and the computers (over ssh) are different processes, so the lock is a file."""
	with open(PATH + ".lock", "w") as lock:
		fcntl.flock(lock, fcntl.LOCK_EX)
		state = load()
		_clean(state, time.time())
		yield state
		with open(os.open(PATH + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
			json.dump(state, f, ensure_ascii=False, indent=1)
		os.replace(PATH + ".tmp", PATH)


def _clean(state, now):
	keep = {"draft": KEEP_DRAFT, "done": KEEP_DONE, "failed": KEEP_DONE}
	state["tasks"] = [t for t in state["tasks"] if now - t["created"] < keep.get(t["status"], float("inf"))]
	state["computers"] = {n: c for n, c in state["computers"].items() if now - c["seen"] < KEEP_COMPUTER}
	for t in state["tasks"]:
		if t["status"] == "working" and now - state["computers"].get(t["by"], {"seen": 0})["seen"] > LOST:
			_dropped(t)


def _dropped(task):
	"""The computer went away in the middle of it"""
	if task["tries"] >= MAX_TRIES:
		task.update(status="failed", result="Komputer dwa razy przerwał w połowie.")
	else:
		task.update(status="waiting", by=None)


def _find(state, tid):
	return next((t for t in state["tasks"] if t["id"] == tid), None)


# ---------- for the bot ----------

def get(tid):
	return _find(load(), tid)


def add(kind, text, by_owner, mail, about):
	"""A draft: send() puts it in the queue. by_owner: the owner wrote the text, otherwise it is a guess made from the email."""
	with _state() as state:
		task = {"id": secrets.token_hex(3), "created": time.time(), "kind": kind, "text": text[:MAX_TEXT], "by_owner": by_owner,
			"mail": mail, "about": about, "computer": None, "status": "draft", "by": None, "tries": 0, "branch": None,
			"result": None, "message_id": None, "told": None}
		state["tasks"].append(task)
	return task


def change(tid, **values):
	with _state() as state:
		task = _find(state, tid)
		if task:
			task.update(values)
	return task


def send(tid, computer):
	"""Into the queue. Returns the task, None when it is gone or a computer is already on it."""
	with _state() as state:
		task = _find(state, tid)
		if not task or task["status"] == "working":
			return None
		task.update(computer=computer, status="waiting", by=None, tries=0, told="waiting")
	return task


def remove(tid):
	"""Returns the task, None when it is gone or a computer is on it"""
	with _state() as state:
		task = _find(state, tid)
		if not task or task["status"] == "working":
			return None
		state["tasks"].remove(task)
	return task


def news():
	"""Tasks whose status Telegram does not know yet"""
	with _state() as state:  # which also gives up on lost computers
		return [dict(t) for t in state["tasks"] if t["status"] != "draft" and t["told"] != t["status"]]


def computers(now=None):
	"""[(name, label, is it online)], the ones online first"""
	now = now or time.time()
	found = [(n, f"{c['system']} ({n})", now - c["seen"] < ONLINE) for n, c in load()["computers"].items()]
	return sorted(found, key=lambda c: (not c[2], c[1]))


def where(task):
	if task["computer"] == MYSELF:
		return "zrobisz to sam"
	name = task["by"] or task["computer"]
	if name == ANY:
		return "dowolny komputer"
	return next((label for n, label, _ in computers() if n == name), name)


def describe(task):
	"""What Telegram shows about a task"""
	lines = [f"💻 Zadanie {task['id']} ({KINDS[task['kind']]})", task["text"], f"E-mail: {task['about']['from']}, {task['about']['subject']}"]
	if task["status"] != "draft":
		lines.append(f"{STATUS[task['status']]}, {where(task)}")
	return "\n".join(lines)


# ---------- for the computers ----------

def hello(name, system, busy=""):
	"""A computer is awake. Returns the tasks it may take, the oldest first."""
	with _state() as state:
		state["computers"][name] = {"system": system, "seen": time.time(), "busy": busy}
		return [t for t in state["tasks"] if t["status"] == "waiting" and t["computer"] in (name, ANY)]


def take(tid, name):
	"""Returns the task, None when someone else has it"""
	with _state() as state:
		task = _find(state, tid)
		if not task or task["status"] != "waiting" or task["computer"] not in (name, ANY, MYSELF):
			return None
		task.update(status="working", by=name, tries=task["tries"] + 1)
		# Without a hello it would look lost at once
		state["computers"].setdefault(name, {"system": "?", "seen": 0, "busy": ""})["seen"] = time.time()
	return task


def finish(tid, name, ok, result, branch=None):
	with _state() as state:
		task = _find(state, tid)
		if not task or task["status"] in ("draft", "done") or (task["status"] == "working" and task["by"] != name):
			return None
		task.update(status="done" if ok else "failed", by=name, result=str(result)[:MAX_RESULT], branch=branch)
	return task


def release(name):
	"""The watcher on that computer starts again: what it was doing before is not being done"""
	with _state() as state:
		for t in state["tasks"]:
			if t["status"] == "working" and t["by"] == name:
				_dropped(t)


def goodbye(name):
	release(name)
	with _state() as state:
		state["computers"].pop(name, None)


def mail_of(task):
	"""The email of a task for the computer: {text, eml, files: {name: content}}, contents in base64. None when it is gone."""
	import mails
	letter = mails.letter_of(task["mail"])
	if letter is None:
		return None
	files = {}
	for part in letter.walk():
		content = None if part.is_multipart() or not part.get_filename() else part.get_payload(decode=True)
		if content:
			files[part.get_filename()] = base64.b64encode(content).decode()
	return {"text": mails.plain(letter), "eml": base64.b64encode(letter.as_bytes()).decode(), "files": files}


def main(args):
	action, args = args[0], args[1:]
	if action == "list":
		return load()["tasks"]
	if action == "hello":
		return hello(*args)
	if action == "take":
		return take(*args)
	if action == "mail":
		import private_settings
		for name in ("LOTTO_MAIL_URL", "LOTTO_MAIL_KEY"):
			os.environ.setdefault(name, private_settings.get(name))
		task = get(args[0])
		return mail_of(task) if task else None
	if action in ("done", "fail"):  # the result comes on stdin
		tid, name, branch = args
		return finish(tid, name, action == "done", sys.stdin.read().strip(), branch or None)
	if action == "release":
		return release(*args)
	if action == "goodbye":
		return goodbye(*args)
	raise SystemExit(f"Unknown command {action}")


if __name__ == "__main__":
	if len(sys.argv) < 2 or not all(re.fullmatch(r"[\w .()/-]*", a) for a in sys.argv[1:]):
		raise SystemExit("tasks.py list | hello NAME SYSTEM [BUSY] | take ID NAME | mail ID | done|fail ID NAME BRANCH | release NAME | goodbye NAME")
	print(json.dumps(main(sys.argv[1:])))

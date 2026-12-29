import json
import os
import re
import shutil
import subprocess
import sys
import time


def run(cmd):
	try:
		return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10, text=True).stdout.strip()
	except Exception:
		return ""


def base_url():
	# Tailscale name works from any device on the tailnet; fall back to the LAN address
	try:
		host = json.loads(run(["tailscale", "status", "--json"]))["Self"]["DNSName"].rstrip(".")
	except Exception:
		host = run(["hostname", "-I"]).split(" ")[0]
	return f"http://{host}"


def links():
	url = base_url()
	return {
		"Dashboard": url,
		"Home Assistant": f"{url}:8123",
		"AdGuard Home": f"{url}:3000",
		"Portainer": f"{url}:9000",
		"Paperless": f"{url.replace('http://', 'https://')}:8444",
	}


def power():
	# Bits from vcgencmd get_throttled: 0x1 undervoltage now, 0x10000 undervoltage since boot
	try:
		flags = int(run(["vcgencmd", "get_throttled"]).split("=")[1], 16)
	except Exception:
		return "unknown"
	if flags & 0x1:
		return "Undervoltage now"
	if flags & 0x10000:
		return "Undervoltage since boot"
	return "OK"


_UNITS = {"year": "r.", "month": "mies.", "week": "tyg.", "hour": "godz.", "minute": "min"}


def in_polish(s):
	"""What status() says, for Pandora's messages; the Homepage and the Tab5 show the English"""
	def unit(m):
		n, name = m[1], m[2]
		return f"{n} {'dzień' if n == '1' else 'dni'}" if name == "day" else f"{n} {_UNITS[name]}"
	return {
		**s,
		"power": {"Undervoltage now": "za niskie napięcie", "Undervoltage since boot": "było za niskie napięcie od startu",
			"unknown": "nie wiadomo"}.get(s["power"], s["power"]),
		"uptime": re.sub(r"(\d+) (year|month|week|day|hour|minute)s?", unit, s["uptime"]),
		"containers": s["containers"].replace("running", "działa"),
	}


def status():
	temp = run(["vcgencmd", "measure_temp"]).replace("temp=", "").replace("'C", " °C")
	uptime = run(["uptime", "-p"]).replace("up ", "")
	disk = shutil.disk_usage("/")
	names = run(["docker", "ps", "-a", "--format", "{{.Names}} {{.State}}"]).splitlines()
	running = [n.split()[0] for n in names if n.endswith(" running")]
	return {
		"temp": temp,
		"power": power(),
		"uptime": uptime,
		"disk_free": f"{disk.free / 1e9:.1f} GB",
		"containers": f"{len(running)}/{len(names)} running",
		"stopped": [n.split()[0] for n in names if not n.endswith(" running")],
		"bot": run(["systemctl", "is-active", "telebot"]),
		"updated": time.strftime("%H:%M"),
	}


def internet():
	# Internet latency (internet.py); the dashboard must not fail with it
	try:
		import internet as net
		return net.dashboard()
	except Exception as e:
		return {"internet_ms": -1, "internet_ms_max": -1, "internet_loss": -1, "internet_error": str(e)[:80]}


def bot_status():
	import access
	import bot_stats
	import claude_limits

	people = access.load()
	try:
		with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "pandora_reminders.json")) as f:
			reminders = len(json.load(f))
	except FileNotFoundError:
		reminders = 0
	return {
		**bot_stats.today(),
		**claude_limits.summary(),
		"users_allowed": len(people["allowed"]),
		"users_pending": len(people["pending"]),
		"reminders": reminders,
	}


if __name__ == "__main__":
	# Write status JSON for the dashboard; replace atomically so it is never read half-written
	import weather
	path = sys.argv[1]
	with open(path + ".tmp", "w") as f:
		json.dump({**status(), **bot_status(), **weather.dashboard(), **internet()}, f)
	os.replace(path + ".tmp", path)

	# Catering menu for the Tab5 dashboard, next to status.json
	try:
		import diet
		diet_path = os.path.join(os.path.dirname(path), "diet.json")
		menu = diet.dashboard()
		# Flat fields for the Homepage "Meals" tile: today, or the next catering day once all is eaten.
		# A day without catering (Sunday) is skipped: it has no menu.
		days = [d for d in menu.get("days", []) if d.get("catering")]
		day = next((d for d in days if any(m["status"] != "done" for m in d["meals"])), days[-1] if days else None)
		if day:
			label = "Today" if day.get("today") else "Next"
			kcal = f"{day['kcal']} kcal" if day.get("kcal") else "no menu"
			menu["tile_day"] = f"{label} {day['date']} · {kcal} · catering until {menu.get('end', '?')}"
			keys = {"Śniadanie": "breakfast", "Obiad": "lunch", "Kolacja": "dinner"}
			for m in day["meals"]:
				mark = " ✓" if m["status"] == "done" else ""
				menu[keys.get(m["meal"], m["meal"].lower())] = f"{m['time']} {m['name']}{mark}"
		else:
			# The meal rows stay empty and custom.css hides them; the tile's title links to Dietly
			menu["tile_day"] = "No catering planned"
		with open(diet_path + ".tmp", "w") as f:
			json.dump(menu, f, ensure_ascii=False)
		os.replace(diet_path + ".tmp", diet_path)
	except Exception as e:
		print(f"diet.json: {e}", file=sys.stderr)

	# Tab5 dashboard state (battery, Wi-Fi, uptime) for the Homepage tile, read from the Tab5 itself
	import time
	import urllib.request
	tab5 = {"updated": time.strftime("%H:%M")}
	try:
		with urllib.request.urlopen("http://tab5.local/status.json", timeout=5) as r:
			t = json.load(r)
		up = int(t.get("uptime_s", 0))
		tab5.update({
			"state": "online",
			"battery": t.get("battery", {}).get("text", ""),
			"wifi": f"{t.get('rssi', 0)} dBm",
			"uptime": f"{up // 86400}d {up // 3600 % 24}h {up // 60 % 60}m",
			"sd": t.get("sd", "").removeprefix("sd ").split(" (GET")[0],
			"version": t.get("version", ""),
			"camera": "Locked" if t.get("camera_blocked") else ("On, someone is watching" if t.get("camera_live") else "Unlocked"),
		})
	except Exception as e:
		tab5.update({"state": "offline", "battery": "", "wifi": "", "uptime": "", "sd": "", "camera": "", "version": str(e)[:60]})
	tab5_path = os.path.join(os.path.dirname(path), "tab5.json")
	with open(tab5_path + ".tmp", "w") as f:
		json.dump(tab5, f, ensure_ascii=False)
	os.replace(tab5_path + ".tmp", tab5_path)

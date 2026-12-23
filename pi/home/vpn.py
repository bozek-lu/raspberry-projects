"""Browsing through home: homepi as a Tailscale exit node, for hotel and cafe Wi-Fi (Pandora's /vpn)."""
import datetime
import json
import subprocess


def state():
	"""{"ready", "problem", "days_left"}: can other devices send their traffic through homepi, and for how
	many days its Tailscale key is still valid (None: it does not expire)."""
	try:
		out = subprocess.run(["tailscale", "status", "--json"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=15, text=True).stdout
		me = json.loads(out)["Self"]
		with open("/proc/sys/net/ipv4/ip_forward") as f:
			forwarding = f.read().strip() == "1"
	except Exception:
		return {"ready": False, "problem": "Tailscale na homepi nie odpowiada", "days_left": None}
	problem = None
	if not me.get("Online"):
		problem = "homepi nie jest połączone z Tailscale"
	elif not me.get("ExitNodeOption"):
		problem = "homepi nie jest zatwierdzone jako exit node (login.tailscale.com, Machines, homepi, Edit route settings)"
	elif not forwarding:
		problem = "przekazywanie ruchu (ip_forward) jest wyłączone"
	return {"ready": problem is None, "problem": problem, "days_left": days_left(me.get("KeyExpiry"))}


def days_left(expiry, now=None):
	if not expiry:
		return None
	now = now or datetime.datetime.now(datetime.timezone.utc)
	return (datetime.datetime.fromisoformat(expiry.replace("Z", "+00:00")) - now).days


def message():
	s = state()
	if not s["ready"]:
		return f"🙀 Internet przez dom nie działa: {s['problem']}."
	text = (
		"🏠 Internet przez dom jest gotowy. Włącz go w obcym Wi-Fi:\n"
		"• iPhone, iPad: aplikacja Tailscale, Exit Node, homepi\n"
		"• Mac, Windows: ikona Tailscale, Exit Nodes, homepi\n"
		"Po powrocie wybierz None. Prędkość ogranicza domowy upload."
	)
	if s["days_left"] is not None:
		text += f"\n🔑 Klucz homepi w Tailscale wygasa za {s['days_left']} dni."
	return text


if __name__ == "__main__":
	print(message())

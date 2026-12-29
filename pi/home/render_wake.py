import json
import logging
import os
import re
import socket
import time

# Wakes the sleeping render PC (Wake-on-LAN) when a new .job waits for it. The MAC is RENDER_PC_MAC in ~/.env.
# A job wakes the PC at most ATTEMPTS times, and never again once the PC has seen it: somebody who puts the PC
# to sleep during a render wants it asleep.
ATTEMPTS = 5
AWAKE = 120  # seconds since the PC last asked for jobs; it asks every 10


def packet(mac):
	digits = re.sub(r"[^0-9a-fA-F]", "", mac)
	if len(digits) != 12:
		raise ValueError("RENDER_PC_MAC is not a MAC address")
	return b"\xff" * 6 + bytes.fromhex(digits) * 16


def send(mac):
	with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
		s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
		for _ in range(3):
			s.sendto(packet(mac), ("255.255.255.255", 9))


def read(path):
	try:
		with open(path, encoding="utf-8") as f:
			return f.read().strip()
	except OSError:
		return ""


def paused(folder):
	# Paused from Telegram, or on the PC itself (PAUZA.bat), which the PC reports in its status
	return os.path.exists(os.path.join(folder, "PAUZA.txt")) or read(os.path.join(folder, "status.txt")).endswith("pauza")


def resumed(folder):
	"""After /render_wznow: a sleeping PC cannot correct its last status itself"""
	path = os.path.join(folder, "status.txt")
	if read(path).endswith("pauza"):
		os.remove(path)


def tick(folder, seen, mac, send=send, now=None):
	"""Called every minute; seen = when the PC last asked for jobs. True when it sent a wake-up packet."""
	now = now or time.time()
	state_path = os.path.join(folder, "budzenie.json")
	try:
		old = json.loads(read(state_path) or "{}")
	except ValueError:
		old = {}
	state = {}
	jobs = os.path.join(folder, "zlecenia")
	for name in os.listdir(jobs):
		if name.endswith(".json"):
			arrived = os.path.getmtime(os.path.join(jobs, name))
			key = f"{name}:{int(arrived)}"
			state[key] = ATTEMPTS if seen > arrived else old.get(key, 0)
	wake = bool(mac) and now - seen > AWAKE and not paused(folder) and any(n < ATTEMPTS for n in state.values())
	if wake:
		state = {k: min(n + 1, ATTEMPTS) for k, n in state.items()}
	if state != old:
		with open(state_path + ".tmp", "w") as f:
			json.dump(state, f)
		os.replace(state_path + ".tmp", state_path)
	if wake:
		send(mac)
		logging.info("Waking the render PC")
	return wake

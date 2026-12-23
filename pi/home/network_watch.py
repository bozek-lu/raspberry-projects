"""Unknown devices on the home network: Pandora's alert and naming a device by answering it.

network_devices.py (cron, every 5 minutes) lists every device it sees for the first time and cannot tie to a
known one under "strangers" in ~/cache/network_seen_state.json. Pandora asks new_devices() once a minute, sends
one message per device and calls sent(). Answering that message with a name saves it in ~/network_names.json.
"""
import json
import os

import network_devices

STRANGERS = network_devices.SEEN_STATE
NAMES = network_devices.NAMES
STATE = os.path.expanduser("~/pandora_network.json")
KEPT = 100


def _state():
	return network_devices.load(STATE, None)


def new_devices():
	"""Devices not announced yet, oldest first. The very first call announces nothing."""
	strangers = network_devices.load(STRANGERS, {}).get("strangers", [])
	state = _state()
	if state is None:
		network_devices.save(STATE, {"done": [s["mac"] for s in strangers], "alerts": {}})
		return []
	return [s for s in reversed(strangers) if s["mac"] not in state["done"]]


def sent(device, message_id):
	"""Remember that this device was announced, and in which Telegram message"""
	state = _state() or {"done": [], "alerts": {}}
	state["done"] = (state["done"] + [device["mac"]])[-KEPT:]
	state["alerts"][str(message_id)] = {"mac": device["mac"], "mdns": device.get("mdns", "")}
	state["alerts"] = dict(list(state["alerts"].items())[-KEPT:])
	network_devices.save(STATE, state)


def message(device):
	if device.get("mdns"):
		what = f"„{device['mdns']}”"
	elif network_devices.is_private(device["mac"]):
		what = "telefon albo laptop z prywatnym adresem"
	else:
		what = device["name"]
	return (
		f"🚨 Obcy w sieci: {what}\nIP {device['ip']}, MAC {device['mac']}, widzę go od {device['at']}.\n\n"
		"Znasz go? Odpowiedz na tę wiadomość nazwą, a zapamiętam. "
		"Jeśli nie, zmień hasło do Wi-Fi albo zablokuj go w routerze. Ja mogę najwyżej syknąć."
	)


def is_alert(message_id):
	return str(message_id) in (_state() or {}).get("alerts", {})


def name_device(message_id, name):
	"""Name the device from that alert. A device that gives its own name is remembered by it, because phones
	and laptops change their private MAC. Returns the saved name."""
	device = _state()["alerts"][str(message_id)]
	name = " ".join(name.split())[:40]
	mdns = device["mdns"].lower()
	key = mdns if mdns and mdns not in network_devices.GENERIC_NAMES else device["mac"]
	names = network_devices.load(NAMES, {})
	names[key] = name
	network_devices.save(NAMES, names)
	return name

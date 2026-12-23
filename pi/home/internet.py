import json
import os
import re
import socket
import time
import urllib.request

# Whole-home internet traffic, read from the router's UPnP byte counters (no login needed on the LAN).
# pi_status.py calls dashboard() every minute; the rate is the change since the previous call.
# The router's control URL is found by SSDP and cached, so no LAN address is written here.
STATE = "/home/lbx/cache/internet.json"
SERVICE = "urn:schemas-upnp-org:service:WANCommonInterfaceConfig:1"
WRAP = 1 << 32  # many routers keep 32-bit counters: they wrap every 4 GB


def load():
	try:
		with open(STATE) as f:
			return json.load(f)
	except Exception:
		return {}


def save(state):
	os.makedirs(os.path.dirname(STATE), exist_ok=True)
	with open(STATE + ".tmp", "w") as f:
		json.dump(state, f)
	os.replace(STATE + ".tmp", STATE)


def discover():
	"""Control URL of the router's WANCommonInterfaceConfig service, or None"""
	s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
	s.settimeout(3)
	msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\nMX: 2\r\n"
	       "ST: urn:schemas-upnp-org:device:InternetGatewayDevice:1\r\n\r\n")
	try:
		s.sendto(msg.encode(), ("239.255.255.250", 1900))
		reply = s.recv(4096).decode(errors="replace")
	except OSError:
		return None
	finally:
		s.close()
	m = re.search(r"^location:\s*(\S+)", reply, re.I | re.M)
	if not m:
		return None
	desc_url = m.group(1)
	with urllib.request.urlopen(desc_url, timeout=5) as r:
		desc = r.read().decode(errors="replace")
	for st, ctl in re.findall(r"<serviceType>([^<]+)</serviceType>.*?<controlURL>([^<]+)</controlURL>", desc, re.S):
		if st == SERVICE:
			return urllib.request.urljoin(desc_url, ctl)
	return None


def soap(url, action):
	body = (f'<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
	        f's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body><u:{action} xmlns:u="{SERVICE}"/>'
	        f'</s:Body></s:Envelope>')
	req = urllib.request.Request(url, data=body.encode(), headers={
		"Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{SERVICE}#{action}"'})
	with urllib.request.urlopen(req, timeout=5) as r:
		return int(re.search(r"<New\w+>(\d+)<", r.read().decode()).group(1))


def counters(state):
	url = state.get("url") or discover()
	if not url:
		raise RuntimeError("no UPnP router found")
	try:
		got = soap(url, "GetTotalBytesReceived"), soap(url, "GetTotalBytesSent")
	except Exception:
		url = discover()  # the router may have restarted on another port
		if not url:
			raise
		got = soap(url, "GetTotalBytesReceived"), soap(url, "GetTotalBytesSent")
	state["url"] = url
	return got


def delta(new, old):
	d = new - old
	if d < 0 and old > WRAP * 0.75:  # wrapped; a smaller drop means the router restarted
		d += WRAP
	return d if d >= 0 else None


def dashboard():
	"""{"internet_down": bytes/s, "internet_up": bytes/s} over the last minute; -1 when unknown"""
	state = load()
	out = {"internet_down": -1, "internet_up": -1}
	try:
		down, up = counters(state)
	except Exception as e:
		out["internet_error"] = str(e)[:80]
		save(state)
		return out
	now = time.time()
	prev = state.get("prev")
	if prev and 10 < now - prev["t"] < 600:
		dd, du = delta(down, prev["down"]), delta(up, prev["up"])
		secs = now - prev["t"]
		if dd is not None:
			out["internet_down"] = round(dd / secs)
		if du is not None:
			out["internet_up"] = round(du / secs)
	state["prev"] = {"t": now, "down": down, "up": up}
	save(state)
	return out


if __name__ == "__main__":
	print(dashboard())

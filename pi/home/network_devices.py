import json
import os
import socket
import struct
import subprocess
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

# Writes the Homepage "Devices on network" tile data and the Tab5's arrivals/departures (cron, every 5 minutes).
# Names: optional ~/network_names.json (stays on the Pi), keyed by MAC or by the name a device gives over mDNS:
# {"aa:bb:cc:dd:ee:ff": "Living room TV", "Someones-MacBook": "Work laptop"}. The mDNS key survives a laptop or
# phone changing its private MAC. Without an entry: the mDNS name (kept per MAC so a sleeping phone keeps it).
HOME = "/home/lbx"
OUT = f"{HOME}/server/homepage/public/devices.json"
NAMES = f"{HOME}/network_names.json"
CACHE = f"{HOME}/cache"
MANUF = f"{CACHE}/manuf"
SEEN = f"{CACHE}/network_seen.json"
SEEN_STATE = f"{CACHE}/network_seen_state.json"
MANUF_URL = "https://www.wireshark.org/download/automated/data/manuf"
IFACE = "eth0"
NEW_FOR = 24 * 3600
# Not seen for this long = gone. Phones asleep miss a scan now and then; this keeps them from flapping.
AWAY_AFTER = 15 * 60
EVENTS_KEPT = 20
# mDNS names many devices share: they do not tell one phone from another
GENERIC_NAMES = {"iphone", "ipad", "android", "localhost"}


def run(cmd):
	try:
		return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, text=True).stdout
	except Exception:
		return ""


def load(path, default):
	try:
		with open(path) as f:
			return json.load(f)
	except Exception:
		return default


def save(path, data):
	with open(path + ".tmp", "w") as f:
		json.dump(data, f, ensure_ascii=False)
	os.replace(path + ".tmp", path)


def own_address():
	info = json.loads(run(["ip", "-j", "-4", "addr", "show", IFACE]))[0]["addr_info"][0]
	with open(f"/sys/class/net/{IFACE}/address") as f:
		mac = f.read().strip()
	return mac, info["local"], info["prefixlen"]


def gateway():
	routes = json.loads(run(["ip", "-j", "-4", "route", "show", "default"]) or "[]")
	return routes[0].get("gateway") if routes else None


def sweep(ip, prefix):
	# Pinging every address makes each live host answer ARP, even if it drops the ping itself
	if prefix < 22:
		return
	base = int.from_bytes(bytes(map(int, ip.split("."))), "big") & ~((1 << (32 - prefix)) - 1)
	hosts = [".".join(str(b) for b in (base + i).to_bytes(4, "big")) for i in range(1, (1 << (32 - prefix)) - 1)]
	with ThreadPoolExecutor(64) as pool:
		list(pool.map(lambda h: run(["ping", "-c1", "-W1", h]), hosts))


def neighbours():
	found = {}
	for n in json.loads(run(["ip", "-j", "-4", "neigh", "show", "dev", IFACE]) or "[]"):
		states = n.get("state", [])
		if n.get("lladdr") and not {"FAILED", "INCOMPLETE"} & set(states):
			found[n["lladdr"].lower()] = n["dst"]
	return found


def mdns_name(ip):
	"""The name a device answers to over mDNS ("Someones-iPhone"), or None"""
	q = ".".join(reversed(ip.split("."))) + ".in-addr.arpa"
	qname = b"".join(bytes([len(p)]) + p.encode() for p in q.split(".")) + b"\0"
	pkt = struct.pack(">HHHHHH", 0, 0, 1, 0, 0, 0) + qname + struct.pack(">HH", 12, 0x8001)  # PTR, unicast reply
	s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
	s.settimeout(1)
	try:
		for dst in ((ip, 5353), ("224.0.0.251", 5353)):
			try:
				s.sendto(pkt, dst)
				while True:
					r, src = s.recvfrom(2048)
					if src[0] == ip:
						break
			except OSError:
				continue
			name = parse_ptr(r)
			if name:
				return name.removesuffix(".local")
	finally:
		s.close()
	return None


def parse_ptr(r):
	"""The first PTR answer's name in a DNS reply, or None"""
	def skip(i):
		while r[i]:
			if r[i] >= 192:
				return i + 2
			i += 1 + r[i]
		return i + 1

	def read(i):
		out, hops = [], 0
		while r[i] and hops < 20:
			if r[i] >= 192:
				i, hops = ((r[i] & 63) << 8) | r[i + 1], hops + 1
				continue
			out.append(r[i + 1:i + 1 + r[i]].decode(errors="replace"))
			i += 1 + r[i]
		return ".".join(out)

	try:
		qd, an = struct.unpack(">HH", r[4:8])
		i = 12
		for _ in range(qd):
			i = skip(i) + 4
		for _ in range(an):
			i = skip(i)
			typ, _, _, size = struct.unpack(">HHIH", r[i:i + 10])
			if typ == 12:
				return read(i + 10) or None
			i += 10 + size
	except (IndexError, struct.error):
		pass
	return None


def vendors():
	# Wireshark's MAC vendor list, refreshed monthly
	if not os.path.exists(MANUF) or time.time() - os.path.getmtime(MANUF) > 30 * 86400:
		try:
			with urllib.request.urlopen(MANUF_URL, timeout=30) as r:
				data = r.read()
			with open(MANUF + ".tmp", "wb") as f:
				f.write(data)
			os.replace(MANUF + ".tmp", MANUF)
		except Exception:
			pass
	table = {}
	try:
		with open(MANUF, encoding="utf-8", errors="replace") as f:
			for line in f:
				parts = line.rstrip("\n").split("\t")
				if len(parts) >= 2 and not line.startswith("#") and "/" not in parts[0]:
					table[parts[0].strip().lower()] = parts[1].strip()
	except OSError:
		pass
	return table


def is_private(mac):
	return bool(int(mac[:2], 16) & 2)


def is_stranger(mac, names, seen):
	"""True when nothing ties a MAC seen for the first time to a device that is already known: phones and
	laptops change their private MAC but keep their mDNS name"""
	name = (seen[mac].get("mdns") or "").lower()
	if mac in names or name in names:
		return False
	if not name or name in GENERIC_NAMES:
		return True
	return not any(m != mac and (d.get("mdns") or "").lower() == name for m, d in seen.items())


def describe(mac, names, table, mdns=None):
	if mac in names:
		return names[mac]
	if mdns:
		return names.get(mdns.lower(), mdns)
	if is_private(mac):
		return "Private MAC (phone/laptop)"
	vendor = table.get(mac[:8])
	return f"{vendor} {mac[9:]}" if vendor else mac


def main():
	os.makedirs(CACHE, exist_ok=True)
	my_mac, my_ip, prefix = own_address()
	sweep(my_ip, prefix)
	found = neighbours()
	found[my_mac.lower()] = my_ip

	now = time.time()
	first_run = not os.path.exists(SEEN)
	seen = load(SEEN, {})
	state = load(SEEN_STATE, {"events": []})
	names = {k.lower(): v for k, v in load(NAMES, {}).items()}
	names.setdefault(my_mac.lower(), "homepi (this Pi)")
	table = vendors()
	gw = gateway()
	for mac, ip in found.items():
		if ip == gw:
			names.setdefault(mac, f"Router ({describe(mac, {}, table)})")

	# Per MAC: first seen (for "new"), last seen, since when present, last IP and mDNS name
	# Older files kept only the first-seen time; their first scan here, like the very first, records no arrivals
	quiet = first_run or any(not isinstance(v, dict) for v in seen.values())
	for mac, v in list(seen.items()):
		if not isinstance(v, dict):
			seen[mac] = {"first": v}
	with ThreadPoolExecutor(16) as pool:
		mdns = dict(zip(found, pool.map(mdns_name, found.values())))
	events = state.get("events", [])
	strangers = state.get("strangers", [])

	def event(mac, what):
		events.insert(0, {"name": describe(mac, names, table, seen[mac].get("mdns")), "event": what,
		                  "at": time.strftime("%H:%M", time.localtime(now)), "ts": int(now)})

	for mac, ip in found.items():
		# Devices present on the very first scan don't count as new or as arrivals
		first_time = mac not in seen
		d = seen.setdefault(mac, {"first": 0 if first_run else now})
		if mdns.get(mac):
			d["mdns"] = mdns[mac]
		if first_time and not quiet and is_stranger(mac, names, seen):
			# Pandora announces these (network_watch.py)
			strangers.insert(0, {"mac": mac, "ip": ip, "mdns": d.get("mdns", ""), "name": describe(mac, names, table, d.get("mdns")),
			                     "at": time.strftime("%H:%M", time.localtime(now)), "ts": int(now)})
		if d.get("since") is None or now - d.get("last", 0) > AWAY_AFTER:
			d["since"] = 0 if quiet else now
			if not quiet:
				event(mac, "arrived")
		d["last"], d["ip"] = now, ip
	for mac, d in seen.items():
		if d.get("since") is not None and mac not in found and now - d.get("last", 0) > AWAY_AFTER:
			d.pop("since")
			event(mac, "left")
	state["events"] = events[:EVENTS_KEPT]
	state["strangers"] = strangers[:EVENTS_KEPT]
	save(SEEN, seen)
	save(SEEN_STATE, state)

	# Online: seen now, or recently enough that it has not counted as gone yet
	devices = []
	for mac, d in seen.items():
		if d.get("since") is None:
			continue
		name = describe(mac, names, table, d.get("mdns"))
		if now - d["first"] < NEW_FOR:
			name = "🆕 " + name
		since = time.strftime("%H:%M", time.localtime(d["since"])) if d["since"] else ""
		devices.append({"name": name, "ip": found.get(mac, d.get("ip", "")), "mac": mac, "since": since})
	devices.sort(key=lambda d: tuple(int(p) for p in d["ip"].split(".")))

	summary = {"name": f"{len(devices)} online", "ip": "updated " + time.strftime("%H:%M"), "mac": ""}
	save(OUT, {"count": len(devices), "updated": time.strftime("%Y-%m-%d %H:%M"), "devices": [summary] + devices,
	           "events": state["events"]})


if __name__ == "__main__":
	main()

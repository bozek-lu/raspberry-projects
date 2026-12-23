import re
import subprocess

# Internet latency for the Tab5's internet graph: pi_status.py calls dashboard() every minute, which sends 10 pings
# (0.2 s apart, about 2 s) to a public resolver. Average and worst round trip plus the share lost.
# The router's UPnP traffic counters were tried first and dropped: its hardware acceleration skips them, so they
# counted 31 of 105 MB downloaded and nothing of a video stream.
TARGET = "1.1.1.1"
COUNT = 10


def dashboard():
	"""{"internet_ms": average, "internet_ms_max": worst, "internet_loss": percent}; -1 when unknown"""
	out = {"internet_ms": -1, "internet_ms_max": -1, "internet_loss": -1}
	try:
		text = subprocess.run(["ping", "-q", "-n", "-c", str(COUNT), "-i", "0.2", "-W", "1", TARGET],
		                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=15).stdout
	except Exception as e:
		out["internet_error"] = str(e)[:80]
		return out
	loss = re.search(r"([\d.]+)% packet loss", text)
	if loss:
		out["internet_loss"] = round(float(loss.group(1)))
	rtt = re.search(r"= [\d.]+/([\d.]+)/([\d.]+)/", text)  # rtt min/avg/max/mdev
	if rtt:
		out["internet_ms"] = round(float(rtt.group(1)), 1)
		out["internet_ms_max"] = round(float(rtt.group(2)), 1)
	return out


if __name__ == "__main__":
	print(dashboard())

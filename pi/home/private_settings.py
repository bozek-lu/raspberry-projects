"""Settings that stay out of this public repo: KEY=value lines in ~/.env on the Pi (next to this file).

Read directly, so scripts without python-dotenv (pi_status.py under systemd) get them too:
  HOMEPI_TAILNET   the Pi's Tailscale name, e.g. homepi.<tailnet>.ts.net (HTTPS links)
  HOME_LATITUDE    forecast location, city level (two decimals)
  HOME_LONGITUDE
  HOME_PLACE       the place in Polish locative for Pandora's weather line ("w Warszawie" -> "Warszawie")
  OWNER_NAME       the owner's first name for Pandora's persona
"""
import os

ENV = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


def get(name, default=""):
	value = os.environ.get(name)
	if value:
		return value
	try:
		with open(ENV, encoding="utf-8") as f:
			for line in f:
				key, sep, val = line.strip().partition("=")
				if sep and key.strip() == name:
					return val.strip().strip("\"'") or default
	except OSError:
		pass
	return default

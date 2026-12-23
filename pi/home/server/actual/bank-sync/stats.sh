#!/bin/sh
cd "$(dirname "$0")"
run() {
	docker run --rm --network host --env-file .env -e TZ=Europe/Warsaw -v "$PWD":/app -v /home/lbx/server/homepage/public:/homepage-public -w /app node:22-alpine node "$1"
}
run stats.mjs
# The year in review is open in December and January
case "$(date +%m)" in 12|01) run year.mjs ;; esac
/usr/bin/python3 /home/lbx/year_review.py

"""Telegram side of the Tab5 (tab5.py, notifications.py, chatter.py): photos, alerts, updates, her remarks."""
import asyncio
import datetime
import logging
import os
import random
from zoneinfo import ZoneInfo

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

import chatter
import notifications
import outbox
import pandora
import pi_status
import stickers
import tab5
from bot_common import FILE_TIMEOUT, owner_id
from echo_handler import is_owner

# ---------- Tab5 (living-room dashboard): photos, alerts, updates ----------

async def foto(update: Update, context: ContextTypes.DEFAULT_TYPE):
	"""/foto: a photo from the Tab5's camera, with a button to keep it in the album"""
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	await context.bot.send_chat_action(update.effective_chat.id, "upload_photo")
	try:
		path = await asyncio.to_thread(tab5.photo)
	except tab5.Tab5Error as e:
		await update.message.reply_text(str(e))
		return
	name = os.path.basename(path)
	keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🐱 Do albumu", callback_data=f"t5:album:{name}"),
		InlineKeyboardButton("📷 Jeszcze raz", callback_data="t5:again")]])
	with open(path, "rb") as f:
		await update.message.reply_photo(f, caption="📷 Z kamery Tab5.", reply_markup=keyboard, write_timeout=FILE_TIMEOUT)

async def tab5_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
	query = update.callback_query
	if not is_owner(update):
		await query.answer(pandora.NO_ACCESS)
		return
	parts = query.data.split(":")
	if parts[1] == "album":
		name = os.path.basename(parts[2])
		src = os.path.join(tab5.PHOTOS, name)
		if not os.path.exists(src):
			await query.answer("Nie mam już tego zdjęcia.")
			return
		dest = os.path.join(pandora.PHOTO_DIR, name.replace("tab5-", "pandorka-", 1))
		with open(src, "rb") as a, open(dest, "wb") as b:
			b.write(a.read())
		await query.answer("Zapisane")
		await query.edit_message_caption(f"📷 Z kamery Tab5.\n{random.choice(pandora.PHOTO_SAVED)}")
	elif parts[1] == "again":
		await query.answer()
		try:
			path = await asyncio.to_thread(tab5.photo)
		except tab5.Tab5Error as e:
			await query.message.reply_text(str(e))
			return
		keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("🐱 Do albumu", callback_data=f"t5:album:{os.path.basename(path)}"),
			InlineKeyboardButton("📷 Jeszcze raz", callback_data="t5:again")]])
		with open(path, "rb") as f:
			await query.message.reply_photo(f, caption="📷 Z kamery Tab5.", reply_markup=keyboard, write_timeout=FILE_TIMEOUT)
	elif parts[1] == "update":
		await query.answer()
		answer = await asyncio.to_thread(tab5.update)
		await query.edit_message_text(f"{query.message.text}\n\n⬇️ {answer}\nDam znać, jak wstanie.")

async def tab5_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
	"""/tab5: state and firmware; /tab5 aktualizuj (or update) installs the latest release"""
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	try:
		st = await asyncio.to_thread(tab5.status)
	except Exception:
		await update.message.reply_text("📴 Tab5 nie odpowiada.")
		return
	running, release, newer = await asyncio.to_thread(tab5.update_check)
	if context.args and context.args[0].lower() in ("update", "aktualizuj"):
		answer = await asyncio.to_thread(tab5.update)
		await update.message.reply_text(f"⬇️ {answer}\nDam znać, jak wstanie.")
		return
	cam = {"locked": "🔒 zablokowana", "unlocked": "🔓 odblokowana"}.get(tab5.camera_state(st), "🔴 ktoś patrzy")
	up = int(st.get("uptime_s", 0))
	fw = f"{running}" + (f" (najnowsza: {release})" if release and release != running else " – najnowsza" if release else "")
	text = (f"🖥️ Tab5\n"
		f"Bateria: {tab5.in_polish(st.get('battery', {}).get('text', '?'))}\n"
		f"Wi-Fi: {st.get('rssi', '?')} dBm\n"
		f"Działa od: {up // 86400} d {up // 3600 % 24} h\n"
		f"Kamera: {cam}\n"
		f"Wersja: {fw}")
	keyboard = None
	if newer or (newer is None and release and release != running):
		keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(f"⬇️ Zainstaluj {release}", callback_data="t5:update")]])
	await update.message.reply_text(text, reply_markup=keyboard)

async def tab5_watch(context: ContextTypes.DEFAULT_TYPE):
	"""Every minute: Tab5 events and Pi trouble become alerts (Telegram + the Tab5's Alerts panel)"""
	try:
		alerts = await asyncio.to_thread(tab5.watch)
	except Exception as e:
		logging.warning(f"Tab5 watch failed: {e}")
		alerts = []
	for level, english, polish in alerts:
		notifications.add(level, english)
		if polish:
			await stickers.send(context.bot, owner_id(), stickers.for_alert(level, polish))
			await context.bot.send_message(owner_id(), polish)
	# Ongoing Pi trouble, listed on the Tab5 while it lasts; Telegram only when it starts
	try:
		s = await asyncio.to_thread(pi_status.status)
		conditions = {}  # (level, English for the Tab5) -> Polish for Telegram
		if s["stopped"]:
			names = ", ".join(s["stopped"])
			conditions["bad", f"Stopped on homepi: {names}"] = f"Na homepi nie działa: {names}"
		if s["power"] == "Undervoltage now":
			conditions["bad", "homepi: undervoltage (check the power supply)"] = "homepi ma za niskie napięcie, sprawdź zasilacz"
		for new in notifications.set_conditions(list(conditions)):
			await stickers.send(context.bot, owner_id(), stickers.for_alert(new[0], conditions[new]))
			await context.bot.send_message(owner_id(), f"⚠️ {conditions[new]}")
	except Exception as e:
		logging.warning(f"Pi conditions failed: {e}")

async def speak_up(context: ContextTypes.DEFAULT_TYPE):
	"""Every 10 minutes: maybe a remark of her own on the Tab5 (chatter.py)"""
	try:
		await asyncio.to_thread(chatter.tick)
	except Exception as e:
		logging.warning(f"Remark failed: {type(e).__name__}: {e}")

async def other_senders(context: ContextTypes.DEFAULT_TYPE):
	"""Every minute: Uptime Kuma's alerts, which it sends to Telegram by itself, for the Tab5's list; stickers for those,
	Diun's and the backup's"""
	try:
		await asyncio.to_thread(outbox.kuma_alerts)
	except Exception as e:
		logging.warning(f"Uptime Kuma's alerts not read: {type(e).__name__}: {e}")
	while outbox.outside:  # their sticker comes just after the message, not before
		await stickers.send(context.bot, owner_id(), outbox.outside.popleft())

async def tab5_nightly_update(context: ContextTypes.DEFAULT_TYPE):
	"""03:30: install the latest GitHub release on the Tab5 if it is newer than what runs"""
	try:
		running, release, newer = await asyncio.to_thread(tab5.update_check)
	except Exception:
		return  # offline: the watcher reports that
	if newer:
		answer = await asyncio.to_thread(tab5.update)
		logging.info(f"Tab5 nightly update {running} -> {release}: {answer}")


def register(application):
	application.add_handler(CommandHandler('foto', foto))
	application.add_handler(CommandHandler('tab5', tab5_command))
	application.add_handler(CallbackQueryHandler(tab5_button, pattern=r"^t5:"))
	application.job_queue.run_repeating(tab5_watch, interval=60, first=20)
	application.job_queue.run_repeating(speak_up, interval=600, first=120)
	application.job_queue.run_repeating(other_senders, interval=60, first=40)
	application.job_queue.run_daily(tab5_nightly_update, time=datetime.time(3, 30, tzinfo=ZoneInfo("Europe/Warsaw")))

"""Telegram side of renders on the PC with the RTX card (render_modul.py, render_wake.py), and files from other people."""
import asyncio
import datetime
import json
import logging
import os
import re
import time
import types

from telegram import Update
from telegram.error import BadRequest, TelegramError
from telegram.ext import ContextTypes, MessageHandler, filters

import access
import outbox
import render_progress
import render_wake
from bot_common import download, owner_id
from echo_handler import is_allowed

# Files from other people wait here for the owner. They are only stored: never unpacked, opened or run.
RECEIVED_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "telegram-files")

def may_send_files(update: Update):
	"""People whose Telegram IDs are in TELEGRAM_FILE_SENDERS (~/.env, comma separated) and who have access"""
	senders = [s.strip() for s in os.getenv("TELEGRAM_FILE_SENDERS", "").split(",")]
	return str(update.effective_user.id) in senders and is_allowed(update)

def received_path(user_id, name):
	# The name comes from the sender: no folders, no hidden files, nothing odd
	name = re.sub(r"[^\w.\- ]+", "_", re.split(r"[\\/]", name or "")[-1]).lstrip(". ")[-100:] or "plik"
	folder = os.path.join(RECEIVED_DIR, str(int(user_id)))
	os.makedirs(folder, mode=0o700, exist_ok=True)
	return os.path.join(folder, datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f-") + name)

async def save_received(update: Update, context: ContextTypes.DEFAULT_TYPE):
	message = update.message
	item = message.document or message.photo[-1]
	name = message.document.file_name if message.document else "zdjecie.jpg"
	if item.file_size and item.file_size > 20 * 1024 * 1024:
		await message.reply_text("Za ciężkie, Telegram pozwala mi unieść najwyżej 20 MB.")
		return
	path = received_path(update.effective_user.id, name)
	try:
		await download(context, item.file_id, path)
		os.chmod(path, 0o600)
	except Exception as e:
		logging.error(f"Saving a received file failed: {type(e).__name__}: {e}")
		await message.reply_text("❌ Telegram nie oddał mi pliku. Wyślij go jeszcze raz.", reply_to_message_id=message.message_id)
		return
	await message.reply_text("📦 Mam. Leży u mojego człowieka.", reply_to_message_id=message.message_id)
	await context.bot.send_message(owner_id(), f"📦 {access.name_of(update.effective_user.id)} przysyła plik: {name}\nNie otwierałam. Leży w {path}")

# ---- Renders on the PC with the RTX card (render_modul.py, a friend's module; its key is in siec_klucz.txt on the Pi)

renderer = None

def render_senders():
	"""The owner first (gets the notices), then TELEGRAM_RENDER_SENDERS from ~/.env"""
	return [owner_id()] + [int(s) for s in os.getenv("TELEGRAM_RENDER_SENDERS", "").split(",") if s.strip()]

def film_chat(ordered_by):
	"""Films go to the people in TELEGRAM_RENDER_SENDERS, not to the owner, even when the owner ordered them"""
	people = [p for p in render_senders()[1:] if access.state(p) == "allowed"]
	if int(ordered_by) in people:
		return int(ordered_by)
	return people[0] if people else owner_id()

def render_header(render, name, chat):
	who = access.name_of(chat).split(" (@")[0]
	try:
		with open(render.p("zlecenia", name + ".json"), encoding="utf-8") as f:
			job = json.load(f)
		seconds = round((job["do"] - job["od"] + 1) / 30)
		length = f" ({seconds // 60} min {seconds % 60} s filmu)" if seconds >= 60 else f" ({seconds} s filmu)"
	except (OSError, ValueError, KeyError, TypeError):
		length = ""
	return f"🎬 {who} zleca render: {name}{length}"

def announce_render(render, name, chat):
	"""One message to the owner when somebody else orders a render; render_progress_tick keeps it up to date"""
	now = time.time()
	header = render_header(render, name, chat)
	line, _ = render_progress.state(render.dir, name, {"since": now}, render.seen, now)
	text = f"{header}\n{line}"
	# Through Pandora's own bot, not the module, so the Tab5 and the sticker follow like for her other messages
	bot, loop = render.pandora
	wait = lambda call: asyncio.run_coroutine_threadsafe(call, loop).result(timeout=90)
	message = wait(bot.send_message(owner_id(), text))
	old = render_progress.add(render.dir, name, message.message_id, header, text, now)
	if old:
		wait(bot.edit_message_text(f"{header}\n🔁 Zastąpione nowszym zleceniem.", chat_id=owner_id(), message_id=old))

def keep_for_tab5(fields, file, message):
	"""The module answers the owner's /render commands past Pandora's bot: the Tab5 lists these answers too"""
	photo = types.SimpleNamespace(input_file_content=file[2]) if file and file[0] == "photo" else None
	token = outbox.answering.set(True)
	try:
		outbox.sent({**fields, "photo": photo}, message)
	except Exception as e:
		logging.warning(f"Not kept for the Tab5: {type(e).__name__}: {e}")
	finally:
		outbox.answering.reset(token)

def start_renderer():
	# Without the key or with the port taken she works as before, only without renders
	global renderer
	try:
		from render_modul import Render

		class BotOnlyRender(Render):
			def _route(self, h, method):
				# Jobs come only through Telegram, not from other computers on the network
				if h.path.startswith("/nowe"):
					return 403, b""
				return super()._route(h, method)

			def _accept(self, data, chat):
				name = super()._accept(data, chat)
				if name and str(chat) != str(owner_id()):
					try:
						announce_render(self, name, chat)
					except Exception as e:
						logging.warning(f"No notice about a new render: {type(e).__name__}")
				return name

			def _call(self, method, fields, file=None):
				# Finished films and the note about them; the module itself retries when sending fails
				if method == "sendDocument" or (method == "sendMessage" and str(fields.get("text", "")).startswith("Film ")):
					fields = {**fields, "chat_id": film_chat(fields["chat_id"])}
				result = super()._call(method, fields, file)
				if method.startswith("send"):
					keep_for_tab5(fields, file, result)
				film = re.match(r"Film (\S+) gotowy", str(fields.get("text", ""))) if method == "sendMessage" else None
				if film:
					render_progress.film_sent(self.dir, film[1])
				return result

		renderer = BotOnlyRender(os.getenv("TELEGRAM_API_TOKEN"), allowed=render_senders())
	except Exception as e:
		logging.error(f"Renders are off: {type(e).__name__}: {e}")

class RenderMessage(filters.MessageFilter):
	"""/render... commands and .job files"""
	def filter(self, message):
		text = (message.text or "").lower()
		name = (message.document.file_name or "") if message.document else ""
		return bool(re.match(r"/render(_\w+)?(@\w+)?(\s|$)", text)) or name.endswith(".job")

async def render_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not update.message or not is_allowed(update) or update.effective_user.id not in render_senders():
		return
	if not renderer:
		await update.message.reply_text("Renderowanie nie działa, zajrzyj do logu bota.")
		return
	if (update.message.text or "").lower().startswith("/render_wznow"):
		render_wake.resumed(renderer.dir)
	renderer.pandora = (context.bot, asyncio.get_running_loop())
	renderer.handle(update.to_dict())

async def wake_render_pc(context: ContextTypes.DEFAULT_TYPE):
	if renderer:
		await asyncio.to_thread(render_wake.tick, renderer.dir, renderer.seen, os.getenv("RENDER_PC_MAC"))

async def render_progress_tick(context: ContextTypes.DEFAULT_TYPE):
	if not renderer:
		return
	for name, message_id, text, final in await asyncio.to_thread(render_progress.due, renderer.dir, renderer.seen):
		try:
			await context.bot.edit_message_text(text, chat_id=owner_id(), message_id=message_id)
		except BadRequest as e:
			# The owner deleted the message: stop following it
			final = final or "not modified" not in str(e).lower()
		except TelegramError:
			continue  # next time
		await asyncio.to_thread(render_progress.shown, renderer.dir, name, message_id, text, final)


def register(application):
	# Before the handlers for commands and files, so a .job goes to the renderer
	start_renderer()
	application.add_handler(MessageHandler(RenderMessage(), render_message))
	application.job_queue.run_repeating(wake_render_pc, interval=60, first=60)
	application.job_queue.run_repeating(render_progress_tick, interval=15, first=20)

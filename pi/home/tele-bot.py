import asyncio
import datetime
import html
import json
import logging
import os
import random
import re
import time
from echo_handler import *
import pi_status
import morning
import bot_stats
import lotto
import lotto_tickets
import mails
import pandora
import review
import receipts
import banksync
import chatter
import piano
import diet
import notifications
import outbox
import tab5
import network_watch
import recap
import reminders
import render_wake
import stickers
import tasks
import vpn
import year_review
import tempfile
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from telegram import Update
from telegram.error import TelegramError
from telegram.ext import (Application, ApplicationBuilder, CallbackQueryHandler, CommandHandler, ContextTypes, ExtBot, MessageHandler, filters)

load_dotenv()

logging.basicConfig(
	format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
	level=logging.INFO
)
# httpx logs request URLs, which contain the bot token
logging.getLogger("httpx").setLevel(logging.WARNING)
# The scheduler logs every run of the once-a-minute piano song check
logging.getLogger("apscheduler").setLevel(logging.WARNING)
TELEGRAM_API_TOKEN = os.getenv("TELEGRAM_API_TOKEN")


class CountingBot(ExtBot):
	# Every Bot API call goes through _post, so this counts all outgoing messages in one place and keeps them for the
	# Tab5 (outbox.py). Trouble there must not look like a failed message.
	async def _post(self, endpoint, data=None, **kwargs):
		art = await stickers.before(self, endpoint, data or {})
		result = await super()._post(endpoint, data, **kwargs)
		# her stickers belong to the message that follows, which is counted and kept
		is_send = endpoint.startswith("send") and endpoint not in ("sendChatAction", "sendSticker")
		if is_send:
			bot_stats.record_sent()
		if is_send or endpoint in ("editMessageText", "editMessageCaption", "deleteMessage"):
			try:
				if is_send:
					await asyncio.to_thread(outbox.sent, data or {}, result, art)
				else:
					await asyncio.to_thread(outbox.changed, endpoint, data or {}, result)
			except Exception as e:
				logging.warning(f"Not kept for the Tab5: {type(e).__name__}: {e}")
		return result

class PandoraApplication(Application):
	# What she sends while handling a message or a tap is an answer; the rest she started herself (outbox.answering)
	async def process_update(self, update):
		token = outbox.answering.set(True)
		message = getattr(update, "effective_message", None)
		turn = stickers.begin(getattr(message, "text", None), tap=update.callback_query.data if getattr(update, "callback_query", None) else None,
			file=bool(getattr(message, "effective_attachment", None)))
		try:
			await super().process_update(update)
		finally:
			stickers.end(turn)
			outbox.answering.reset(token)

async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_allowed(update):
		await request_access(update, context)
		return
	await stickers.send(context.bot, update.effective_chat.id, "wave")
	await context.bot.send_message(chat_id=update.effective_chat.id, text="Mrrr? Tu Dorcia. Nie wołaj mnie, sama przyjdę, jak zechcę. Co tam?")

async def access_decision(update: Update, context: ContextTypes.DEFAULT_TYPE):
	query = update.callback_query
	if not is_owner(update):
		await query.answer(pandora.NO_ACCESS)
		return
	action, user_id = query.data.split(":")
	name = access.name_of(user_id)
	if action == "accept":
		access.set_state(user_id, name, "allowed")
		await query.edit_message_text(f"✅ {name} ma dostęp.")
		await context.bot.send_message(user_id, "Mój człowiek mówi, że jesteś w porządku. Napisz /help, pokażę ci, co umiem (jak będę miała ochotę).")
	elif action == "reject":
		access.set_state(user_id, name, "rejected")
		await query.edit_message_text(f"❌ Odrzucono: {name}")
	elif action == "remove":
		access.set_state(user_id, name, None)
		await query.edit_message_text(f"Usunięto: {name}")
	await query.answer()

async def send_morning(context: ContextTypes.DEFAULT_TYPE):
	owner = os.getenv("TELEGRAM_OWNER_ID")
	text = await asyncio.to_thread(morning.build_message)
	await stickers.send(context.bot, owner, stickers.for_morning(text))
	await context.bot.send_message(owner, text, disable_web_page_preview=True)
	bot_stats.record_morning()
	# Now and then a photo of herself, because she can
	if random.random() < 0.3:
		with open(pandora.random_photo(), "rb") as photo:
			await context.bot.send_photo(owner, photo)
	await send_review(context, owner)
	await retry_receipts(context, owner)

async def send_recap(context: ContextTypes.DEFAULT_TYPE):
	"""Sundays at 18:00 and /tydzien"""
	text = await asyncio.to_thread(recap.build_message)
	await stickers.send(context.bot, owner_id(), "chart")
	await context.bot.send_message(owner_id(), text[:4096], disable_web_page_preview=True)

async def recap_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	await send_recap(context)

async def send_year(context: ContextTypes.DEFAULT_TYPE):
	text = await asyncio.to_thread(year_review.message)
	await stickers.send(context.bot, owner_id(), "calendar")
	await context.bot.send_message(owner_id(), text[:4096], disable_web_page_preview=True)

async def year_end(context: ContextTypes.DEFAULT_TYPE):
	"""Daily at 18:00; sends the year in review on 31 December"""
	today = datetime.datetime.now(ZoneInfo("Europe/Warsaw")).date()
	if (today.month, today.day) == (12, 31):
		await send_year(context)

async def year_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	await send_year(context)

async def vpn_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	await update.message.reply_text(await asyncio.to_thread(vpn.message))

# ---------- unknown devices on the network ----------

async def announce_strangers(context: ContextTypes.DEFAULT_TYPE):
	"""Every minute: a device the network scan saw for the first time (Telegram + the Tab5's Alerts panel)"""
	for device in network_watch.new_devices():
		await stickers.send(context.bot, owner_id(), "detective")
		message = await context.bot.send_message(owner_id(), network_watch.message(device))
		network_watch.sent(device, message.message_id)
		notifications.add("bad", f"Unknown device on the network: {device['name']}")

class StrangerAnswer(filters.MessageFilter):
	def filter(self, message):
		return bool(message.reply_to_message) and network_watch.is_alert(message.reply_to_message.message_id)

async def name_stranger(update: Update, context: ContextTypes.DEFAULT_TYPE):
	name = network_watch.name_device(update.message.reply_to_message.message_id, update.message.text)
	await update.message.reply_text(f"Dobrze, to „{name}”. Obwąchałam, może zostać.")

# Caption that sends a photo straight to Pandora's album instead of Paperless
CAT_CAPTIONS = ("kot", "pandora", "pandorka", "🐱", "🐈")

def photo_choice(message_id):
	return InlineKeyboardMarkup([[
		InlineKeyboardButton("🧾 Paragon", callback_data=f"ph:doc:{message_id}"),
		InlineKeyboardButton("🐱 Pandorka", callback_data=f"ph:cat:{message_id}"),
	]])

# Telegram's default 5 s is too short for fetching photos from a Pi now and then
FILE_TIMEOUT = 60

async def download(context: ContextTypes.DEFAULT_TYPE, file_id, path):
	file = await context.bot.get_file(file_id, read_timeout=FILE_TIMEOUT)
	await file.download_to_drive(path, read_timeout=FILE_TIMEOUT)

async def save_cat_photo(context: ContextTypes.DEFAULT_TYPE, file_id):
	name = datetime.datetime.now().strftime("pandorka-%Y%m%d-%H%M%S.jpg")
	try:
		await download(context, file_id, os.path.join(pandora.PHOTO_DIR, name))
	except Exception as e:
		logging.error(f"Saving cat photo failed: {e}")
		return "Telegram nie oddał mi zdjęcia. Wyślij je jeszcze raz."
	return random.choice(pandora.PHOTO_SAVED)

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

async def photo_or_document(update: Update, context: ContextTypes.DEFAULT_TYPE):
	# Other people's pictures and files are ignored, unless the owner listed them as file senders.
	# The owner's files and PDFs go to Paperless. Photos: the caption decides, or Pandora asks.
	if not is_owner(update):
		if may_send_files(update):
			await save_received(update, context)
		return
	message = update.message
	if message.photo:
		file_id = message.photo[-1].file_id
		caption = (message.caption or "").strip()
		first_word = caption.lower().split()[0] if caption else ""
		if first_word in CAT_CAPTIONS or first_word.startswith(("🐱", "🐈")):
			await message.reply_text(await save_cat_photo(context, file_id), reply_to_message_id=message.message_id)
		elif caption:
			await start_receipt(context, message, file_id, f"paragon-{datetime.date.today().isoformat()}.jpg", caption)
		else:
			context.chat_data.setdefault("photos", {})[str(message.message_id)] = file_id
			await message.reply_text("📷 Co to jest?", reply_markup=photo_choice(message.message_id), reply_to_message_id=message.message_id)
		return
	doc = message.document
	if doc.file_size and doc.file_size > 20 * 1024 * 1024:
		await message.reply_text("Za ciężkie, Telegram pozwala mi unieść najwyżej 20 MB.")
		return
	# MIDI files go to the keyboard's songs, audio files to the piano queue
	kind = piano.kind_of(doc.file_name, doc.mime_type)
	if kind:
		await piano_file(context, message, doc.file_id, doc.file_name, kind, ".mid" if kind == "midi" else ".mp3")
		return
	if not (doc.mime_type == "application/pdf" or (doc.mime_type or "").startswith("image/")):
		await message.reply_text("Biorę zdjęcia i PDF-y (paragony) oraz MIDI i pliki audio (keyboard). Resztę zrzucam ze stołu.")
		return
	await start_receipt(context, message, doc.file_id, doc.file_name or "dokument", message.caption)

async def start_receipt(context: ContextTypes.DEFAULT_TYPE, message, file_id, name, title):
	fd, path = tempfile.mkstemp(suffix=os.path.splitext(name)[1])
	os.close(fd)
	try:
		await download(context, file_id, path)
	except Exception as e:
		logging.error(f"Receipt download failed: {e}")
		os.remove(path)
		await message.reply_text("❌ Telegram nie oddał mi pliku. Wyślij go jeszcze raz.", reply_to_message_id=message.message_id)
		return
	await message.reply_text("📥 Mam! Paperless czyta, to potrwa minutę albo dwie.", reply_to_message_id=message.message_id)
	context.application.create_task(process_receipt(context, message.chat_id, message.message_id, path, name, title))

async def photo_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
	query = update.callback_query
	if not is_owner(update):
		await query.answer(pandora.NO_ACCESS)
		return
	_, kind, message_id = query.data.split(":")
	await query.answer()
	file_id = context.chat_data.get("photos", {}).pop(message_id, None)
	if not file_id:
		await query.edit_message_text("Zgubiłam to zdjęcie (pewnie po drzemce). Wyślij je jeszcze raz.")
		return
	if kind == "cat":
		await query.edit_message_text(await save_cat_photo(context, file_id))
	else:
		await query.edit_message_text("🧾 Paragon, biorę.")
		await start_receipt(context, query.message.reply_to_message or query.message, file_id,
			f"paragon-{datetime.date.today().isoformat()}.jpg", None)

async def process_receipt(context: ContextTypes.DEFAULT_TYPE, chat_id, reply_to, path, name, title):
	async def say(text, **kwargs):
		await context.bot.send_message(chat_id, text, reply_to_message_id=reply_to, disable_web_page_preview=True, **kwargs)
	try:
		task_id = await asyncio.to_thread(receipts.upload, path, name, title)
		doc_id, error = await asyncio.to_thread(receipts.wait_for_document, task_id)
	except Exception as e:
		logging.error(f"Paperless upload failed: {e}")
		await say("❌ Nie mogę dosięgnąć Paperless. Ktoś zamknął drzwi?")
		return
	finally:
		os.remove(path)
	if error:
		await say(f"❌ Paperless go nie przyjął: {error}")
		return
	try:
		doc = await asyncio.to_thread(receipts.document, doc_id)
		info = await asyncio.to_thread(receipts.extract, doc.get("content"))
	except Exception as e:
		logging.error(f"Receipt reading failed: {e}")
		doc, info = {"id": doc_id}, None
	receipts.log_receipt(doc_id, info, "unread")

	# Exactly the same file sent before: Paperless keeps both, so ask what to do
	earlier = receipts.duplicates(doc)
	if earlier:
		receipts.set_status(doc_id, "duplicate")
		first = earlier[0]
		await say(f"🔁 Ten sam plik już jest w Paperless: #{first['id']} {first.get('title', '')}\n{receipts.link(first['id'])}\nCo z nowym?",
			reply_markup=receipts.duplicate_buttons(doc_id))
		return

	if not receipts.matchable(info):
		await say(f"🗂️ Schowane w Paperless: {receipts.link(doc_id)}\nNie znalazłam kwoty i daty, więc nie szukam w budżecie.")
		return
	if not title:
		try:
			await asyncio.to_thread(receipts.rename, doc_id, info)
		except Exception as e:
			logging.error(f"Paperless rename failed: {e}")
	await say(f"🗂️ {receipts.describe(info)}\n{receipts.link(doc_id)}")
	await first_match(context, chat_id, doc_id, info)

async def first_match(context: ContextTypes.DEFAULT_TYPE, chat_id, doc_id, info):
	# Nothing in the budget yet: ask the bank for fresh transactions (rate-limited), then look again
	result = await match_receipt(context, chat_id, doc_id, info)
	if result != "none":
		return
	ok, reason = banksync.allowed()
	if not ok:
		receipts.remember(doc_id, info)
		await context.bot.send_message(chat_id, f"⏳ W budżecie jeszcze nie ma {receipts.describe(info)}. Nie pytam banku ({reason}). Sprawdzę rano.")
		return
	await context.bot.send_message(chat_id, f"🏦 W budżecie jeszcze nie ma {receipts.describe(info)}. Pytam bank o świeże wyciągi…")
	synced = await asyncio.to_thread(banksync.run)
	if synced:
		result = await match_receipt(context, chat_id, doc_id, info)
	if result == "none":
		receipts.remember(doc_id, info)
		why = "Bank jeszcze go nie pokazuje (płatności kartą wchodzą zwykle po 1–2 dniach)." if synced else "Bank nie odpowiedział."
		await context.bot.send_message(chat_id, f"⏳ {why} Sprawdzę rano.")
	if synced:
		# The fresh transactions may also fit receipts that were already waiting
		await retry_receipts(context, chat_id, skip=doc_id)

async def match_receipt(context: ContextTypes.DEFAULT_TYPE, chat_id, doc_id, info):
	"""Link the receipt if its spending is in Actual. Returns linked / choose / duplicate / none."""
	try:
		free, taken = await asyncio.to_thread(receipts.candidates, info)
	except Exception as e:
		logging.error(f"Receipt match failed: {e}")
		return "none"
	if len(free) == 1:
		await asyncio.to_thread(receipts.attach, doc_id, free[0])
		await context.bot.send_message(chat_id, f"🔗 Paragon {receipts.describe(info)} przypięty w budżecie do: {receipts.describe_tx(free[0])}")
		return "linked"
	if free:
		receipts.remember(doc_id, info)
		await context.bot.send_message(chat_id, f"🤔 {receipts.describe(info)} pasuje do kilku wydatków. Który to?",
			reply_markup=receipts.picker(doc_id, free))
		return "choose"
	if taken:
		# The only matching spending already has a receipt: most likely the same receipt again
		receipts.forget(doc_id)
		receipts.set_status(doc_id, "duplicate")
		earlier = receipts.receipt_of(taken[0])
		await context.bot.send_message(chat_id,
			f"🔁 {receipts.describe(info)}: ten wydatek ({receipts.describe_tx(taken[0])}) ma już paragon #{earlier}\n{receipts.link(earlier)}\nTo chyba ten sam. Co z nowym?",
			reply_markup=receipts.duplicate_buttons(doc_id), disable_web_page_preview=True)
		return "duplicate"
	return "none"

async def retry_receipts(context: ContextTypes.DEFAULT_TYPE, chat_id, skip=None):
	for doc_id, info in receipts.pending().items():
		if doc_id == skip:
			continue
		if receipts.expired(info):
			receipts.forget(doc_id)
			receipts.set_status(doc_id, "unmatched")
			await context.bot.send_message(chat_id, f"🤷 Przez {receipts.RETRY_DAYS} dni nie znalazłam w budżecie {receipts.describe(info)}. Zostaje tylko w Paperless: {receipts.link(doc_id)}",
				disable_web_page_preview=True)
		else:
			await match_receipt(context, chat_id, doc_id, info)
	try:
		await asyncio.to_thread(receipts.write_tile)
	except Exception as e:
		logging.error(f"Receipts tile failed: {e}")

async def duplicate_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
	query = update.callback_query
	if not is_owner(update):
		await query.answer(pandora.NO_ACCESS)
		return
	_, doc_id, action = query.data.split(":")
	await query.answer()
	if action == "del":
		try:
			await asyncio.to_thread(receipts.delete, int(doc_id))
		except Exception as e:
			logging.error(f"Paperless delete failed: {e}")
			await query.edit_message_text("Nie udało się usunąć, Paperless się zaparł. Usuń ręcznie: " + receipts.link(doc_id))
			return
		await query.edit_message_text(f"🗑️ Usunęłam nowy #{doc_id}. Leży w koszu Paperless przez 30 dni, gdybyś żałował.")
	else:
		await query.edit_message_text(f"📚 Zostawiam oba. Nowy to #{doc_id}.")

async def receipt_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
	query = update.callback_query
	if not is_owner(update):
		await query.answer(pandora.NO_ACCESS)
		return
	_, doc_id, tx_id = query.data.split(":", 2)
	await query.answer()
	info = receipts.pending_info(doc_id)
	if not info:
		await query.edit_message_text("Ten paragon już załatwiony.")
		return
	if tx_id == "none":
		await query.edit_message_text(f"{receipts.describe(info)}: dobra, poszukam jeszcze rano.")
		return
	free, _ = await asyncio.to_thread(receipts.candidates, info)
	tx = next((t for t in free if t["id"] == tx_id), None)
	if not tx:
		await query.edit_message_text("Tego wydatku już nie widzę albo ma już paragon.")
		return
	await asyncio.to_thread(receipts.attach, int(doc_id), tx)
	await query.edit_message_text(f"🔗 Paragon {receipts.describe(info)} przypięty do: {receipts.describe_tx(tx)}")

# --- Piano songs for the keyboard (EZ-310 + Tab5) ---
# One conversion at a time: each one keeps three Pi cores busy
PIANO_LOCK = asyncio.Lock()
# Where the computer converter lives (HTML: tap a command in Telegram to copy it)
PC_HINT = (
	"💻 <b>Nuty na komputerze</b>: skrypt <code>tools/piano-convert.py</code> w repo raspberry-projects. "
	"Raz zainstalowany (<code>--install</code>) działa w tle i sam bierze piosenki wysłane „na komputer”.\n\n"
	"<b>Mac</b>\n"
	"<code>cd ~/raspberry-projects &amp;&amp; git pull &amp;&amp; python3 tools/piano-convert.py --install</code>\n"
	"Pierwszy raz (pobiera repo):\n"
	"<code>git clone https://github.com/bozek-lu/raspberry-projects.git ~/raspberry-projects</code>\n\n"
	"<b>Windows</b> (PowerShell)\n"
	"<code>cd ~\\claude\\raspberry-projects; git pull; python tools\\piano-convert.py --install</code>\n\n"
	"Bez <code>--install</code> skrypt spisze to, co czeka teraz, i się zakończy. Pierwsze uruchomienie instaluje "
	"ok. 1 GB (torch) i pobiera model. Potrzebny Python 3.10+ i ssh do mnie. Gotowe nuty sama ci wyślę.")

def piano_choice(entry):
	qid, seconds = entry["id"], entry.get("seconds")
	return InlineKeyboardMarkup([
		[InlineKeyboardButton("💻 Dokładnie na komputerze", callback_data=f"pn:pc:{qid}"),
		 InlineKeyboardButton("🗑️ Usuń", callback_data=f"pn:del:{qid}")],
		# The Pi is the last resort: slow (accurate) or rough (fast)
		[InlineKeyboardButton(f"⚡ Szybko na Pi (~{piano.estimate(seconds, True)} min, mniej dokładnie)", callback_data=f"pn:fast:{qid}")],
		[InlineKeyboardButton(f"🎯 Dokładnie na Pi (~{piano.estimate(seconds, False)} min)", callback_data=f"pn:acc:{qid}")],
	])

async def youtube_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
	message = update.message
	await message.reply_text("📥 Pobieram dźwięk…", reply_to_message_id=message.message_id)
	context.application.create_task(fetch_and_ask(context, message.chat_id, message.message_id,
		piano.fetch_link, piano.find_link(message.text)))

async def fetch_and_ask(context: ContextTypes.DEFAULT_TYPE, chat_id, reply_to, fetch, *args):
	"""Put the audio in the queue, then ask where to turn it into notes."""
	try:
		entry = await asyncio.to_thread(fetch, *args)
	except Exception as e:
		logging.error(f"Piano fetch failed: {e}")
		entry = {"ok": False, "error": str(e)}
	if not entry.get("ok"):
		await context.bot.send_message(chat_id, f"❌ Nie wyszło: {entry.get('error')}", reply_to_message_id=reply_to)
		return
	await context.bot.send_message(chat_id, f"🎵 {piano.describe(entry)} czeka w kolejce. Jak spisać nuty?",
		reply_markup=piano_choice(entry), reply_to_message_id=reply_to)

async def piano_file(context: ContextTypes.DEFAULT_TYPE, message, file_id, file_name, kind, default_ext):
	"""A MIDI file goes to the songs; an audio file goes to the queue."""
	path = piano.incoming_path(file_name, default_ext)
	try:
		await download(context, file_id, path)
	except Exception as e:
		logging.error(f"Piano file download failed: {e}")
		await message.reply_text("❌ Telegram nie oddał mi pliku. Wyślij go jeszcze raz.", reply_to_message_id=message.message_id)
		return
	title = (message.caption or "").strip() or os.path.splitext(file_name or "")[0] or "piosenka"
	if kind == "midi":
		result = await asyncio.to_thread(piano.add_midi, path, title)
		if result.get("ok"):
			channels = ", ".join(map(str, result.get("channels", []))) or "brak"
			await message.reply_text(f"🎹 Dodane do piosenek: {piano.describe(result)}\nKanały z nutami: {channels} "
				"(światła EZ-310: 1 = prawa ręka, 2 = lewa).", reply_to_message_id=message.message_id)
		else:
			await message.reply_text(f"❌ Nie wyszło: {result.get('error')}", reply_to_message_id=message.message_id)
		return
	await message.reply_text("📥 Mam, wkładam do kolejki…", reply_to_message_id=message.message_id)
	context.application.create_task(fetch_and_ask(context, message.chat_id, message.message_id, piano.fetch_file, path, title))

async def audio_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
	message = update.message
	audio = message.audio or message.voice
	name = getattr(audio, "file_name", None) or (f"{audio.title}.ogg" if getattr(audio, "title", None) else None)
	if audio.file_size and audio.file_size > 20 * 1024 * 1024:
		await message.reply_text("Za ciężkie, Telegram pozwala mi unieść najwyżej 20 MB. Wyślij link do YouTube.")
		return
	await piano_file(context, message, audio.file_id, name, "audio", ".ogg")

async def piano_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
	query = update.callback_query
	if not is_owner(update):
		await query.answer(pandora.NO_ACCESS)
		return
	_, action, qid = query.data.split(":", 2)
	await query.answer()
	entry = next((e for e in piano.queue() if e["id"] == qid), None)
	if not entry:
		await query.edit_message_text("Tego już nie ma w kolejce (pewnie gotowe albo usunięte). /piano pokaże piosenki.")
		return
	if action == "del":
		await asyncio.to_thread(piano.drop, qid)
		await query.edit_message_text(f"🗑️ Usunięte z kolejki: {piano.describe(entry)}")
	elif action == "pc":
		piano.request_computer(qid)
		online = [w for w in piano.workers() if w["online"]]
		if online:
			await query.edit_message_text(f"⏳ {html.escape(piano.describe(entry))}: nuty spisze komputer "
				f"{html.escape(online[0]['name'])} (zaczyna w ciągu pół minuty). Gotowe wyślę.", parse_mode="HTML")
		else:
			await query.edit_message_text(f"⏳ {html.escape(piano.describe(entry))} czeka na komputer: żaden nie jest "
				f"teraz włączony. Spisze nuty, gdy włączysz Maca/PC.\n\n{PC_HINT}",
				parse_mode="HTML", disable_web_page_preview=True)
	else:
		fast = action == "fast"
		waiting = " Najpierw kończę poprzednią." if PIANO_LOCK.locked() else ""
		await query.edit_message_text(f"⏳ Spisuję nuty: {piano.describe(entry)}, "
			f"{'szybko' if fast else 'dokładnie'}, ~{piano.estimate(entry.get('seconds'), fast)} min.{waiting}")
		context.application.create_task(convert_and_send(context, query.message.chat_id, query.message.message_id, entry, fast))

async def convert_and_send(context: ContextTypes.DEFAULT_TYPE, chat_id, reply_to, entry, fast):
	async with PIANO_LOCK:
		try:
			result = await asyncio.to_thread(piano.convert, entry["id"], fast)
		except Exception as e:
			logging.error(f"Piano conversion failed: {e}")
			result = {"ok": False, "error": str(e)}
	if not result.get("ok"):
		await context.bot.send_message(chat_id, f"❌ Nie wyszło: {result.get('error')}\nPlik zostaje w kolejce (/piano kolejka).",
			reply_to_message_id=reply_to)
		return
	context.bot_data.setdefault("piano_seen", set()).add(song_key(result))
	await send_song(context, chat_id, result, reply_to)

def song_key(song):
	# A song converted again (e.g. accurate on a computer after a fast draft) keeps its file name
	return f"{song['file']}@{song.get('added')}"

async def send_song(context: ContextTypes.DEFAULT_TYPE, chat_id, song, reply_to=None):
	draft = "\n⚡ Szybka wersja: mogą być pomyłki, dokładną zrobisz na komputerze." if song.get("source") == "pi-fast" else ""
	caption = (f"🎹 {piano.describe(song)}\n"
		f"Prawa ręka na kanale 1, lewa na 2 (światła EZ-310). Tab5 znajdzie ją na liście piosenek.{draft}")
	await stickers.send(context.bot, chat_id, "piano")
	try:
		with open(piano.song_path(song), "rb") as f:
			await context.bot.send_document(chat_id, f, filename=song["file"], caption=caption,
				reply_to_message_id=reply_to, write_timeout=FILE_TIMEOUT)
	except Exception as e:
		logging.error(f"Sending MIDI failed: {e}")
		await context.bot.send_message(chat_id, caption + f"\n(plik: {piano.SONGS_URL}/{song['file']})", reply_to_message_id=reply_to)

async def announce_new_songs(context: ContextTypes.DEFAULT_TYPE):
	"""Songs converted on a computer (tools/piano-convert.py) appear in songs.json: send them over."""
	seen = context.bot_data.get("piano_seen")
	current = piano.songs()
	if seen is None:
		context.bot_data["piano_seen"] = {song_key(s) for s in current}
		return
	for song in current:
		if song_key(song) not in seen:
			seen.add(song_key(song))
			if song.get("source") == "computer":
				await send_song(context, os.getenv("TELEGRAM_OWNER_ID"), song)

async def piano_songs(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	if context.args and context.args[0].lower() in ("komputer", "pc", "mac"):
		await update.message.reply_text(PC_HINT, parse_mode="HTML", disable_web_page_preview=True)
		return
	if context.args and context.args[0].lower() in ("kolejka", "queue", "k"):
		waiting = piano.queue()
		if not waiting:
			await update.message.reply_text("Kolejka pusta. Wyślij link do YouTube albo plik audio.")
			return
		await update.message.reply_text(f"⏳ W kolejce do spisania nut: {len(waiting)}\n\n{PC_HINT}",
			parse_mode="HTML", disable_web_page_preview=True)
		for entry in waiting:
			await update.message.reply_text(f"🎵 {piano.describe(entry)}", reply_markup=piano_choice(entry))
		return
	songs = piano.songs()
	if not songs:
		await update.message.reply_text("Jeszcze żadnych piosenek. Wyślij mi link do YouTube, plik audio albo MIDI.")
		return
	lines = [f"• {piano.describe(s)}" for s in songs[-15:]]
	queued = len(piano.queue())
	tail = f"\n\nW kolejce: {queued} (/piano kolejka)" if queued else ""
	await update.message.reply_text("🎹 Piosenki dla keyboardu:\n" + "\n".join(lines) + tail + f"\n\n{piano.SONGS_URL}/songs.json",
		disable_web_page_preview=True)

async def send_review(context: ContextTypes.DEFAULT_TYPE, chat_id, when_empty=None):
	try:
		cats, items = await asyncio.to_thread(review.pending)
	except Exception as e:
		logging.error(f"Spending review failed: {e}")
		if when_empty:
			await context.bot.send_message(chat_id, "Nie mogę dosięgnąć budżetu, ktoś zamknął drzwi. Spróbuję później.")
		return
	if not items:
		if when_empty:
			await context.bot.send_message(chat_id, when_empty)
		return
	await context.bot.send_message(chat_id,
		f"🧾 Przejrzałam twoje wydatki ({len(items)}). Za każdy mogłeś mi kupić lepszą karmę, ale trudno. "
		"Dobrze je poukładałam?")
	for tx in items:
		text, buttons = review.question(tx, cats)
		await context.bot.send_message(chat_id, text, reply_markup=buttons)

async def review_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	await send_review(context, update.effective_chat.id, when_empty="Wszystko poukładane. Mogę wracać do drzemki. 😴")

async def review_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
	query = update.callback_query
	if not is_owner(update):
		await query.answer(pandora.NO_ACCESS)
		return
	_, action, tx_id, *rest = query.data.split(":")
	await query.answer()
	tx = await asyncio.to_thread(review.transaction, tx_id)
	if not tx:
		await query.edit_message_text("Tego wydatku już nie widzę. Może go zjadłam.")
		return
	if action == "ok":
		review.mark_reviewed(tx["id"], tx["date"])
		await query.edit_message_text(f"{review.describe(tx)}\n✅ {tx['category']}")
	elif action == "ch":
		cats = await asyncio.to_thread(review.categories)
		await query.edit_message_reply_markup(review.category_picker(tx["id"], cats))
	elif action in ("set", "rem"):
		cats = await asyncio.to_thread(review.categories)
		index = int(rest[0])
		cat = cats[index]
		await asyncio.to_thread(review.categorize, tx, cat["id"], action == "rem")
		review.mark_reviewed(tx["id"], tx["date"])
		if action == "rem":
			await query.edit_message_text(f"{review.describe(tx)}\n✅ {cat['name']} (zapamiętam dla {tx['payee']})")
		else:
			await query.edit_message_text(f"{review.describe(tx)}\n✅ {cat['name']}", reply_markup=review.remember_button(tx, index))

# --- Catering diet: delivery and meal reminders with a 30-minute snooze ---
async def diet_reminder(context: ContextTypes.DEFAULT_TYPE):
	key = context.job.data["key"]
	today = diet.now().date()
	if not diet.active(today):
		return
	await stickers.send(context.bot, owner_id(), "chef")
	await context.bot.send_message(os.getenv("TELEGRAM_OWNER_ID"), diet.message(key, today), reply_markup=diet.buttons(key, today))

async def delete_diet_message(bot, message_id):
	# Telegram lets a bot delete its own messages for 48 h; an older or already gone one just stays
	if not message_id:
		return
	try:
		await bot.delete_message(os.getenv("TELEGRAM_OWNER_ID"), message_id)
	except TelegramError as e:
		logging.info(f"Diet message {message_id} not deleted: {e}")

async def diet_snoozed(context: ContextTypes.DEFAULT_TYPE):
	key, day = context.job.data["key"], datetime.date.fromisoformat(context.job.data["day"])
	diet.drop_snooze(key, day)
	await context.bot.send_message(os.getenv("TELEGRAM_OWNER_ID"), diet.message(key, day, snoozed=True), reply_markup=diet.buttons(key, day))
	# The new reminder replaces the one that was snoozed
	await delete_diet_message(context.bot, context.job.data.get("message_id"))

def schedule_diet_snooze(job_queue, key, day, at, message_id=None):
	job_queue.run_once(diet_snoozed, when=at, data={"key": key, "day": day.isoformat(), "message_id": message_id}, name=f"diet:{key}:{day.isoformat()}")

async def diet_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
	query = update.callback_query
	if not is_owner(update):
		await query.answer(pandora.NO_ACCESS)
		return
	_, action, key, day = query.data.split(":")
	day = datetime.date.fromisoformat(day)
	# A tap on an older message must not leave its snooze running
	for job in context.job_queue.get_jobs_by_name(f"diet:{key}:{day.isoformat()}"):
		job.schedule_removal()
	diet.drop_snooze(key, day)
	if action == "done":
		diet.mark_done(key, day)
		await query.answer(diet.done_text(key))
		# Done reminders leave the chat; /posilki shows what is eaten
		await delete_diet_message(context.bot, query.message.message_id)
		return
	at = diet.now() + datetime.timedelta(minutes=diet.SNOOZE_MINUTES)
	diet.add_snooze(key, day, at, query.message.message_id)
	schedule_diet_snooze(context.job_queue, key, day, at, query.message.message_id)
	await query.answer(f"Przypomnę o {at.strftime('%H:%M')}")
	await query.edit_message_text(f"{query.message.text}\n\n⏰ Przypomnę o {at.strftime('%H:%M')}.")

def restore_diet_snoozes(job_queue):
	for s in diet.load_snoozes():
		at = datetime.datetime.fromisoformat(s["at"])
		day = datetime.date.fromisoformat(s["day"])
		# Missed during a restart: remind right away, unless it is long gone
		if at < diet.now() - datetime.timedelta(hours=2):
			diet.drop_snooze(s["key"], day)
			continue
		schedule_diet_snooze(job_queue, s["key"], day, max(at, diet.now() + datetime.timedelta(seconds=10)), s.get("message_id"))

async def diet_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	await update.message.reply_text(diet.schedule_text())

async def meals_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	await update.message.reply_text(diet.meals_text())

async def morning_now(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	await send_morning(context)

async def lotto_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	args = context.args
	if args and args[0] in ("dodaj", "add"):
		numbers = lotto.parse_numbers(args[1:])
		if not numbers:
			await update.message.reply_text("Potrzebuję sześciu różnych liczb od 1 do 49, np. /lotto dodaj 3 7 12 25 33 41")
			return
		sets = lotto.my_numbers() + [numbers]
		lotto.save_numbers(sets)
		await update.message.reply_text(f"🎟️ Zapamiętałam zestaw {len(sets)}: {' '.join(map(str, numbers))}. Po losowaniu wpisz /lotto, a powiem, czy stać cię na lepszą karmę.")
		return
	if args and args[0] in ("usuń", "usun", "clear"):
		lotto.save_numbers([])
		await update.message.reply_text("Zapomniałam twoje liczby. I tak było mi wszystko jedno.")
		return
	text = await asyncio.to_thread(lotto.message)
	await update.message.reply_text(text or "Nie mogę znaleźć wyników, ktoś schował kulki pod kanapę.")

async def mail_watch(context: ContextTypes.DEFAULT_TYPE):
	"""Every 10 minutes: new emails in her mailbox, then the Lotto draws (the tickets come from those emails)"""
	try:
		for item in await asyncio.to_thread(mails.tick):
			await send_mail(context, item)
	except Exception as e:
		# The draws must be checked also when an email makes trouble
		logging.error(f"Emails: {type(e).__name__}: {e}")
	await lotto_watch(context)

def keyboard_of(rows):
	return InlineKeyboardMarkup([[InlineKeyboardButton(label, callback_data=data) for label, data in row] for row in rows])

async def send_mail(context: ContextTypes.DEFAULT_TYPE, item):
	key = item["key"]
	record = mails.get(key) if key and item["buttons"] else None
	message = await context.bot.send_message(owner_id(), item["text"][:4096], reply_markup=keyboard_of(mails.menu(key, record)) if record else None,
		disable_notification=item["silent"], disable_web_page_preview=True)
	mails.sent(item, message.message_id)
	if item["tab5"]:
		notifications.add("info", item["tab5"])
	await file_pdfs(context, key, item["files"], message.message_id)

async def file_pdfs(context: ContextTypes.DEFAULT_TYPE, key, names, reply_to):
	"""PDFs of an email into Paperless and the budget"""
	for name in names:
		path = None
		try:
			path = await asyncio.to_thread(mails.save_pdf, key, name)
		except Exception as e:
			logging.error(f"Attachment not fetched: {type(e).__name__}: {e}")
		if path:
			context.application.create_task(process_receipt(context, owner_id(), reply_to, path, name, None))
			mails.filed(key, [name])
		else:
			await context.bot.send_message(owner_id(), f"❌ Nie udało mi się wyjąć z e-maila pliku {name}. Przyślij mi go sam.", reply_to_message_id=reply_to)

def about_mail(record):
	"""What a reminder made from an email says"""
	return (record.get("summary") or f"E-mail: {record['from']}, {record['subject']}")[:reminders.MAX_TEXT]

async def mail_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
	"""The buttons under an email (mails.menu)"""
	query = update.callback_query
	if not is_owner(update):
		await query.answer(pandora.NO_ACCESS)
		return
	_, action, key = query.data.split(":", 2)
	if action == "norule":
		address = mails.drop_rule(key)
		await query.answer("Zapomniałam" if address else "Tej zasady już nie ma.")
		await query.edit_message_text(**mail_list())
		return
	record = mails.get(key)
	if not record:
		await query.answer("Tego e-maila już nie pamiętam.")
		if action != "open":
			await query.edit_message_reply_markup(None)
		return
	message_id = query.message.message_id
	if action in ("main", "remind", "task", "rule"):
		await query.answer()
		await query.edit_message_reply_markup(keyboard_of(mails.menu(key, record, action)))
	elif action == "ok":
		await query.answer("Odhaczone")
		await query.edit_message_reply_markup(None)
	elif action == "open":
		await query.answer()
		message = await query.message.reply_text(mails.text_of(record)[:4096], reply_markup=keyboard_of(mails.menu(key, record)), disable_web_page_preview=True)
		mails.shown(key, message.message_id)
	elif action.startswith("r_"):
		now = datetime.datetime.now(mails.TZ)
		when = {"r_3h": int(time.time()) + 3 * 3600, "r_1d": now.date() + datetime.timedelta(days=1), "r_7d": now.date() + datetime.timedelta(days=7),
			"r_due": mails.reminder_for(record["due"]) if record.get("due") else None}[action]
		if not when:
			await query.answer("Za późno, ten dzień już minął.")
			return
		r = reminders.add(when, about_mail(record))
		if "at" in r:
			await asyncio.to_thread(tab5.poke)
		await query.answer(f"Przypomnę {reminders.when_text(r)}.")
		await query.edit_message_reply_markup(keyboard_of(mails.menu(key, record)))
	elif action.startswith("u_"):
		do = action.removeprefix("u_")
		if not record.get("address") or do not in mails.RULES:
			await query.answer("Nie wiem, kto to wysłał, więc nie mam dla kogo zrobić zasady.", show_alert=True)
			return
		mails.set_rule(record["address"], do, record["from"])
		await query.answer()
		await query.edit_message_reply_markup(keyboard_of(mails.menu(key, record)))
		await query.message.reply_text(f"🔁 {record['from']} ({record['address']})\nOd teraz zawsze: {mails.RULES[do]}\nZmienisz to w /maile.",
			disable_web_page_preview=True, reply_to_message_id=message_id)
	elif action == "file":
		names = mails.not_filed(record)
		await query.answer("Niosę do Paperless" if names else "Już tam są.")
		await file_pdfs(context, key, names, message_id)
		await query.edit_message_reply_markup(keyboard_of(mails.menu(key, mails.get(key))))
	elif action == "text":
		await query.answer()
		try:
			text = await asyncio.to_thread(mails.full_text, key) or "Tego e-maila nie ma już w skrzynce."
		except Exception as e:
			logging.error(f"Email text not fetched: {type(e).__name__}: {e}")
			text = "❌ Skrzynka nie odpowiada. Spróbuj za chwilę."
		await query.message.reply_text(text, disable_web_page_preview=True, reply_to_message_id=message_id)
	elif action == "read":
		await query.answer("Czytam, chwila…")
		try:
			record = await asyncio.to_thread(mails.read_again, key)
		except Exception as e:
			logging.error(f"Email not read again: {type(e).__name__}: {e}")
			await query.message.reply_text("❌ Nie dałam rady go przeczytać. Możesz zobaczyć treść albo dać go komputerowi.", reply_to_message_id=message_id)
			return
		if record:
			await query.edit_message_text(mails.text_of(record)[:4096], reply_markup=keyboard_of(mails.menu(key, record)), disable_web_page_preview=True)
		else:
			await query.message.reply_text("Tego e-maila nie ma już w skrzynce.", reply_to_message_id=message_id)
	elif action == "write":
		await query.answer("Odpowiedz na tę wiadomość (przytrzymaj ją i wybierz Odpowiedz) i napisz, co zrobić z tym e-mailem.", show_alert=True)
	elif action == "teach":
		await query.answer()
		await new_task(query.message, "teach", record.get("task") or "Naucz się obsługiwać takie e-maile.", False, key, record)

class MailAnswer(filters.MessageFilter):
	"""A reply to an email she told about; ? and ! keep their usual meaning"""
	def filter(self, message):
		return bool(message.reply_to_message) and message.chat.type == "private" and not message.text.startswith(("?", "!")) and mails.by_message(message.reply_to_message.message_id) is not None

async def mail_reply(update: Update, context: ContextTypes.DEFAULT_TYPE):
	"""A time makes a reminder, anything else is a task for a computer"""
	key = mails.by_message(update.message.reply_to_message.message_id)
	record = mails.get(key)
	try:
		parsed = reminders.parse_about(update.message.text, about_mail(record))
	except reminders.ReminderError as e:
		await update.message.reply_text(str(e))
		return
	if parsed:
		await add_reminder(update, parsed)
	else:
		await new_task(update.message, "do", update.message.text, True, key, record)

def mail_list():
	"""/maile: the newest emails to open again, and the rules"""
	found, rules = mails.newest(), mails.load()["rules"]
	lines, rows = ["📬 Ostatnie e-maile:"] if found else ["📭 Nie mam żadnych e-maili."], []
	for n, (key, record) in enumerate(found, 1):
		day = datetime.datetime.fromisoformat(record["date"]).astimezone(mails.TZ)
		lines.append(f"{n}. {day:%d.%m} {mails.text_of(record).splitlines()[0][:120]}")
		rows.append((str(n), f"em:open:{key}"))
	rows = [rows[i:i + 4] for i in range(0, len(rows), 4)]
	if rules:
		lines.append("\n🔁 Zasady dla nadawców:")
		for address, rule in rules.items():
			lines.append(f"{rule['name'] or address}: {mails.RULES.get(rule['do'], rule['do'])}")
			rows.append([(f"🗑️ {(rule['name'] or address)[:40]}", f"em:norule:{mails.rule_id(address)}")])
	return {"text": mails.no_links("\n".join(lines))[:4096], "reply_markup": keyboard_of(rows) if rows else None, "disable_web_page_preview": True}

async def mails_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	await update.message.reply_text(**mail_list())

# ---------- tasks for a computer (tasks.py, tools/pandora-tasks.py) ----------

def task_menu(task):
	tid = task["id"]
	if task["status"] == "draft":
		if task["by_owner"] and not task["told"]:  # she cannot tell which of the two the owner means
			return keyboard_of([[("📝 Zrób to raz, z tym e-mailem", f"tk:do:{tid}")], [("🛠️ Naucz się robić tak zawsze", f"tk:teach:{tid}")],
				[("✖️ Anuluj", f"tk:del:{tid}")]])
		rows = [[(f"{'🟢' if online else '⚪'} {label}", f"tk:to:{tid}:{name}")] for name, label, online in tasks.computers()]
		return keyboard_of(rows + [[("💻 Dowolny komputer", f"tk:to:{tid}:{tasks.ANY}")], [("🙋 Zajmę się tym sam", f"tk:to:{tid}:{tasks.MYSELF}")],
			[("✖️ Anuluj", f"tk:del:{tid}")]])
	if task["status"] == "waiting":
		return keyboard_of([[("🔀 Inny komputer", f"tk:move:{tid}"), ("🗑️ Usuń", f"tk:del:{tid}")]])
	if task["status"] in ("failed", "done"):
		return keyboard_of([[("🔁 Jeszcze raz", f"tk:move:{tid}"), ("🗑️ Usuń", f"tk:del:{tid}")]])
	return None

def task_text(task):
	text = tasks.describe(task)
	if task["status"] == "draft":
		text += "\n\n" + ("Raz czy na zawsze?" if task["by_owner"] and not task["told"] else "Kto ma to zrobić?")
	elif task["status"] == "waiting" and task["computer"] == tasks.MYSELF:
		text += f"\nNa komputerze, w folderze raspberry-projects:\npython tools/pandora-tasks.py show {task['id']}"
	elif task["status"] == "waiting" and not any(online for name, _, online in tasks.computers() if task["computer"] in (name, tasks.ANY)):
		text += "\n💤 Teraz żaden taki komputer nie patrzy. Zacznie, gdy się obudzi."
	return mails.no_links(text)[:4096]

async def new_task(message, kind, text, by_owner, key, record):
	task = tasks.add(kind, text, by_owner, key, {"from": record["from"], "subject": record["subject"]})
	sent = await message.reply_text(task_text(task), reply_markup=task_menu(task), disable_web_page_preview=True, reply_to_message_id=message.message_id)
	tasks.change(task["id"], message_id=sent.message_id)

async def task_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
	query = update.callback_query
	if not is_owner(update):
		await query.answer(pandora.NO_ACCESS)
		return
	action, tid, *computer = query.data.split(":", 3)[1:]
	message_id = query.message.message_id
	if action in ("do", "teach"):
		task = tasks.change(tid, kind=action, told="kind")
	elif action == "move":
		task = tasks.get(tid)
		if task and task["status"] != "working":
			task = tasks.change(tid, status="draft", told="kind", created=time.time(), message_id=message_id)
	elif action == "to":
		task = tasks.send(tid, computer[0])
	else:
		task = tasks.get(tid)
		if task and tasks.remove(tid):
			await query.answer("Usunięte")
			await query.edit_message_text(mails.no_links(f"🗑️ Zadanie {tid} usunięte\n{task['text']}")[:4096], disable_web_page_preview=True)
			return
	if not task or task["status"] == "working":
		await query.answer("Komputer już nad tym pracuje." if tasks.get(tid) else "Tego zadania już nie ma.")
		return
	await query.answer()
	await query.edit_message_text(task_text(task), reply_markup=task_menu(task), disable_web_page_preview=True)

async def task_watch(context: ContextTypes.DEFAULT_TYPE):
	"""Every 30 seconds: what the computers did with the tasks"""
	for task in await asyncio.to_thread(tasks.news):
		if task["message_id"]:
			try:
				await context.bot.edit_message_text(task_text(task), owner_id(), task["message_id"], disable_web_page_preview=True,
					reply_markup=task_menu(task) if task["status"] == "waiting" else None)
			except TelegramError as e:
				logging.info(f"Task message not changed: {e}")
		message_id = task["message_id"]
		if task["status"] in ("done", "failed"):
			text = f"{tasks.describe(task)}\n\n{task['result']}"
			if task["branch"]:
				text += f"\n\n🌿 Gałąź {task['branch']} czeka na tym komputerze. Nic nie jest wysłane ani zainstalowane: najpierw ją przejrzyj."
			await stickers.send(context.bot, owner_id(), "computer" if task["status"] == "done" else "grumpy")
			message_id = (await context.bot.send_message(owner_id(), mails.no_links(text)[:4096], reply_markup=task_menu(task), disable_web_page_preview=True)).message_id
		tasks.change(task["id"], told=task["status"], message_id=message_id)

async def tasks_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
	"""/zadania: each open task with its buttons, and which computers are awake"""
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	computers = "\n".join(f"{'🟢' if online else '⚪'} {label}" for _, label, online in tasks.computers())
	waiting = [t for t in tasks.load()["tasks"] if t["status"] in ("waiting", "working", "failed")][-10:]
	await update.message.reply_text(("Komputery:\n" + computers if computers else "Żaden komputer się jeszcze nie zgłosił. Uruchom na nim: python tools/pandora-tasks.py install")
		+ ("" if waiting else "\n\nNie ma żadnych zadań. Drzemię."))
	for task in waiting:
		message = await update.message.reply_text(task_text(task), reply_markup=task_menu(task), disable_web_page_preview=True)
		tasks.change(task["id"], message_id=message.message_id)

async def lotto_watch(context: ContextTypes.DEFAULT_TYPE):
	"""The result of each draw that the tickets are in"""
	waiting = await asyncio.to_thread(lotto_tickets.tick)
	for item in waiting:
		await stickers.send(context.bot, owner_id(), "party" if item["won"] else "lotto")
		await context.bot.send_message(owner_id(), item["text"][:4096], disable_notification=item["silent"])
		lotto_tickets.sent(item)
		if item["tab5"]:
			notifications.add("info", item["tab5"])
	if waiting:
		try:
			await asyncio.to_thread(lotto.write_tile)
		except Exception as e:
			logging.warning(f"Lotto tile not written: {type(e).__name__}: {e}")

# ---------- reminders (reminders.py): Telegram and the Tab5, or the Tab5 alone ----------

SNOOZES = ((10, "10 min"), (60, "1 godz."))
REMIND_HOW = (
	"Powiedz mi tak:\n"
	"/remind za 20 minut wyjąć pranie\n"
	"/remind jutro 9:00 zadzwonić do dentysty\n"
	"/remind w piątek kupić mi lepszą karmę (bez godziny: w porannej wiadomości)\n"
	"/remind tab5 18:30 podlać kwiaty (tylko na ekranie Tab5)\n"
	"Zwykłe „przypomnij mi za godzinę…” też rozumiem."
)

def reminder_choice(r):
	"""Under a new reminder: where it shows, and delete"""
	other = ("both", "📱 Też na Telegramie") if r["where"] == "tab5" else ("tab5", "🖥️ Tylko na Tab5")
	return InlineKeyboardMarkup([[
		InlineKeyboardButton(other[1], callback_data=f"rm:{other[0]}:{r['id']}"),
		InlineKeyboardButton("🗑️ Usuń", callback_data=f"rm:del:{r['id']}"),
	]])

def reminder_saved(r):
	where = "tylko na Tab5" if r["where"] == "tab5" else "tutaj i na Tab5" if "at" in r else "w porannej wiadomości"
	return f"📌 {r['text']}\n🕒 {reminders.when_text(r)}, {where}."

async def add_reminder(update: Update, parsed):
	when, text, where = parsed
	r = reminders.add(when, text, where)
	answers = await asyncio.to_thread(tab5.poke) if "at" in r else True
	note = "" if answers or r["where"] != "tab5" else "\n📴 Tab5 teraz nie odpowiada. Pokaże to, gdy wróci do sieci."
	await update.message.reply_text(reminder_saved(r) + note, reply_markup=reminder_choice(r))

async def remind(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	try:
		parsed = reminders.parse(" ".join(context.args), short=True) if context.args else None
	except reminders.ReminderError as e:
		await update.message.reply_text(str(e))
		return
	if not parsed:
		await update.message.reply_text(REMIND_HOW)
		return
	await add_reminder(update, parsed)

class AsksReminder(filters.MessageFilter):
	"""„Przypomnij mi za 20 minut …”; without a time it stays a normal chat message"""
	def filter(self, message):
		try:
			return reminders.parse_message(message.text) is not None
		except reminders.ReminderError:
			return True

async def remind_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
	try:
		parsed = reminders.parse_message(update.message.text)
	except reminders.ReminderError as e:
		await update.message.reply_text(str(e))
		return
	if parsed:
		await add_reminder(update, parsed)

async def reminder_list(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	items = reminders.load()
	if not items:
		await update.message.reply_text("Nic nie mam do zapamiętania. Pamiętam tylko o kolacji.\n\n" + REMIND_HOW)
		return
	lines = [f"{i}. {reminders.when_text(r)}{' (tylko Tab5)' if r['where'] == 'tab5' else ''}: {r['text']}" for i, r in enumerate(items, 1)]
	buttons = [InlineKeyboardButton(f"🗑️ {i}", callback_data=f"rm:drop:{r['id']}") for i, r in enumerate(items[:20], 1)]
	await update.message.reply_text("\n".join(lines)[:4096], reply_markup=InlineKeyboardMarkup([buttons[i:i + 5] for i in range(0, len(buttons), 5)]))

async def close_reminder_message(bot, r, note):
	"""The message that rang loses its buttons and says what happened"""
	if not r.get("message_id"):
		return
	try:
		await bot.edit_message_text(f"⏰ {r['text']}\n{note}", owner_id(), r["message_id"])
	except TelegramError as e:
		logging.info(f"Reminder message not changed: {e}")

async def answer_reminder(bot, rid, minutes, at, place=""):
	"""Done (0 minutes) or snoozed, in Telegram or on the Tab5. Returns what to say, None when it was gone already."""
	r = reminders.get(rid)
	if not r:
		return None
	if minutes:
		again = max(int(at) + minutes * 60, int(time.time()))
		note = f"💤 Przypomnę {reminders.when_text(reminders.snooze(rid, again))}{place}"
	else:
		reminders.remove(rid)
		note = f"✅ Zrobione{place}"
	await close_reminder_message(bot, r, note)
	return note

async def reminder_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
	query = update.callback_query
	if not is_owner(update):
		await query.answer(pandora.NO_ACCESS)
		return
	_, action, rid = query.data.split(":")
	r = reminders.get(rid)
	if not r:
		await query.answer("Tego przypomnienia już nie ma.")
		if action != "drop":
			await query.edit_message_reply_markup(None)
		return
	if action in ("both", "tab5"):
		if r.get("at", time.time() + 1) <= time.time():
			await query.answer("Ono już dzwoni.")
			return
		r = reminders.set_where(rid, action)
		await query.answer()
		await query.edit_message_text(reminder_saved(r), reply_markup=reminder_choice(r))
	elif action in ("del", "drop"):
		reminders.remove(rid)
		await query.answer("Zapomniałam")
		if action == "del":
			await query.edit_message_text(f"🗑️ {r['text']}\nZapomniałam. To akurat umiem najlepiej.")
		else:
			await close_reminder_message(context.bot, r, "🗑️ Usunięte")
			await query.edit_message_text(f"🗑️ Usunięte: {r['text']}\n/reminders – reszta listy")
	else:  # done, or minutes to snooze
		await query.answer(await answer_reminder(context.bot, rid, int(action) if action.isdigit() else 0, time.time()))
	await asyncio.to_thread(tab5.poke)

async def reminder_tick(context: ContextTypes.DEFAULT_TYPE):
	"""Every 5 seconds: send what is due, and collect taps on the Tab5's card (every minute when nothing rings)"""
	for r in reminders.due_in_telegram():
		keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("✅ Zrobione", callback_data=f"rm:done:{r['id']}")]
			+ [InlineKeyboardButton(f"💤 {label}", callback_data=f"rm:{minutes}:{r['id']}") for minutes, label in SNOOZES]])
		await stickers.send(context.bot, owner_id(), "clock")
		message = await context.bot.send_message(owner_id(), reminders.ring_text(r), reply_markup=keyboard)
		if not reminders.mark_fired(r["id"], r["at"], message.message_id):  # answered on the Tab5 meanwhile
			await close_reminder_message(context.bot, {**r, "message_id": message.message_id}, "✅ Zrobione na Tab5")

	state = context.application.bot_data
	if not reminders.ringing(within=600) and time.time() - state.get("reminders_polled", 0) < 60:
		return
	state["reminders_polled"] = time.time()
	after = reminders.tab5_cursor()
	try:
		last, answers = await asyncio.to_thread(tab5.reminder_answers, after)
	except Exception:
		return  # offline: tab5_watch reports that
	for rid, minutes, at in answers:
		await answer_reminder(context.bot, rid, minutes, at, " (na Tab5)")
	if last != after:
		reminders.tab5_cursor(last)
	if answers:
		await asyncio.to_thread(tab5.poke)

async def users(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	data = access.load()
	if not any(data.values()):
		await update.message.reply_text("Nikt jeszcze nie chciał się ze mną zaprzyjaźnić.")
		return
	labels = {"allowed": "✅", "pending": "⏳", "rejected": "❌"}
	for key, label in labels.items():
		for user_id, name in data[key].items():
			buttons = [InlineKeyboardButton("Usuń", callback_data=f"remove:{user_id}")]
			if key != "allowed":
				buttons.insert(0, InlineKeyboardButton("Akceptuj", callback_data=f"accept:{user_id}"))
			await update.message.reply_text(f"{label} {name}", reply_markup=InlineKeyboardMarkup([buttons]))

# ---------- Tab5 (living-room dashboard): photos, alerts, updates ----------

def owner_id():
	return int(os.getenv("TELEGRAM_OWNER_ID"))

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
	"""/tab5: state and firmware; /tab5 update installs the latest release"""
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
		f"Bateria: {st.get('battery', {}).get('text', '?')}\n"
		f"Wi-Fi: {st.get('rssi', '?')} dBm\n"
		f"Działa: {up // 86400} d {up // 3600 % 24} h\n"
		f"Kamera: {cam}\n"
		f"Firmware: {fw}")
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
		conditions = []
		if s["stopped"]:
			conditions.append(("bad", f"Stopped on homepi: {', '.join(s['stopped'])}"))
		if s["power"] == "Undervoltage now":
			conditions.append(("bad", "homepi: undervoltage (check the power supply)"))
		for level, text in notifications.set_conditions(conditions):
			await stickers.send(context.bot, owner_id(), stickers.for_alert(level, text))
			await context.bot.send_message(owner_id(), f"⚠️ {text}")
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

async def whoami(update: Update, context: ContextTypes.DEFAULT_TYPE):
	await update.message.reply_text(f"Twoje ID: {update.effective_user.id}")

async def help(update: Update, context: ContextTypes.DEFAULT_TYPE):
	text = (
		"Mrrr. Oto, co umiem (kiedy mi się chce):\n\n"
		"roll – rzut kostką\n"
		"pandorka – losowe zdjęcie Pandory\n"
		"/whoami – twoje ID"
	)
	if is_owner(update):
		text += (
			"\n\nTylko dla właściciela:\n"
			"zwykła wiadomość albo ?pytanie – pogadaj ze mną, zapytaj o wydatki, paragony, pogodę, pianino, posiłki, przypomnienia albo stan domu\n"
			"!komenda – polecenie na Raspberry Pi\n"
			"/status – stan Raspberry Pi\n"
			"/foto – zdjęcie z kamery Tab5 (przycisk 🐱 zapisze je do albumu)\n"
			"/tab5 – stan Tab5 i firmware, /tab5 update – zainstaluj najnowszą wersję (sama robię to w nocy)\n"
			"/dashboard – linki do panelu\n"
			"/users – kto ma dostęp do Pandory\n"
			"/remind za 20 minut tekst – przypomnienie tutaj i na Tab5 (też 18:30, jutro 9:00; sam dzień = rano)\n"
			"/remind tab5 18:30 tekst – tylko na ekranie Tab5\n"
			"„przypomnij mi za godzinę…” – to samo zwykłą wiadomością\n"
			"/reminders – lista przypomnień i usuwanie\n"
			"/morning – poranna wiadomość teraz\n"
			"/tydzien – podsumowanie tygodnia teraz (sama wysyłam je w niedzielę o 18:00)\n"
			"/rok – podsumowanie roku (od 1 grudnia do końca stycznia, samo przychodzi 31 grudnia)\n"
			"/vpn – internet przez dom, gdy jesteś w obcym Wi-Fi\n"
			"odpowiedź na „Obcy w sieci” – nazwa dla tego urządzenia\n"
			"/review – sprawdź kategorie ostatnich wydatków\n"
			"/dieta – godziny przypomnień o cateringu (dostawa i posiłki, z drzemką 30 min)\n"
			"/posilki – dzisiejsze posiłki z cateringu i co już zjedzone\n"
			"zdjęcie – zapytam: 🧾 paragon czy 🐱 do albumu (podpis „kot” = od razu do albumu, inny podpis = paragon z tym tytułem)\n"
			"plik albo PDF – prosto do Paperless i do budżetu (najczytelniejsze paragony)\n"
			"e-maile w mojej skrzynce – mówię, co przyszło, a przyciski pozwalają wybrać, co dalej; odpowiedz na taką wiadomość „jutro 9:00” "
			"(przypomnienie) albo napisz, co zrobić (zadanie dla komputera)\n"
			"/maile – ostatnie e-maile i zasady dla nadawców\n"
			"/zadania – co czeka na Maca albo PC\n"
			"/lotto – ostatnie losowanie i twoje kupony z lotto.pl (czytam je z e-maili i sama piszę po losowaniu); dodaj 1 2 3 4 5 6 – liczby z papierowego kuponu, usuń – zapomnij je\n"
			"link do YouTube albo plik audio – pobiorę do kolejki i spiszę nuty (MIDI) dla keyboardu: szybko, dokładnie albo na komputerze\n"
			"plik MIDI – od razu do piosenek dla keyboardu\n"
			"/piano – lista piosenek, /piano kolejka – co czeka na spisanie nut, /piano komputer – jak spisać nuty na komputerze"
		)
	await update.message.reply_text(text)

async def dashboard(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	lines = [f"{name}: {url}" for name, url in pi_status.links().items()]
	await update.message.reply_text("\n".join(lines) + "\n\n(działa z urządzeń w Tailscale)", disable_web_page_preview=True)

async def status(update: Update, context: ContextTypes.DEFAULT_TYPE):
	if not is_owner(update):
		await update.message.reply_text(pandora.NO_ACCESS)
		return
	s = pi_status.status()
	text = (
		f"🍓 Mój ciepły kamyk:\n"
		f"Temperatura: {s['temp']}\n"
		f"Zasilanie: {s['power']}\n"
		f"Uptime: {s['uptime']}\n"
		f"Wolne miejsce: {s['disk_free']}\n"
		f"Kontenery: {s['containers']}"
	)
	if s['stopped']:
		text += f"\nZatrzymane: {', '.join(s['stopped'])}"
	await update.message.reply_text(text)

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

def render_notice(render, name, chat):
	"""One short message to the owner when somebody else orders a render"""
	who = access.name_of(chat).split(" (@")[0]
	try:
		with open(render.p("zlecenia", name + ".json"), encoding="utf-8") as f:
			job = json.load(f)
		seconds = round((job["do"] - job["od"] + 1) / 30)
		length = f" ({seconds // 60} min {seconds % 60} s filmu)" if seconds >= 60 else f" ({seconds} s filmu)"
	except (OSError, ValueError, KeyError, TypeError):
		length = ""
	if render_wake.paused(render.dir):
		when = "Poczeka, bo renderowanie jest wstrzymane. Wznowisz: /render_wznow"
	elif time.time() - render.seen > render_wake.AWAKE:
		when = "Komputer śpi albo jest wyłączony. Spróbuję go obudzić."
	else:
		when = "Twój komputer zaraz zacznie. Wstrzymasz: /render_pauza"
	return f"🎬 {who} zleca render: {name}{length}\n{when}"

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
						self.say(owner_id(), render_notice(self, name, chat))
					except Exception as e:
						logging.warning(f"No notice about a new render: {type(e).__name__}")
				return name

			def _call(self, method, fields, file=None):
				# Finished films and the note about them; the module itself retries when sending fails
				if method == "sendDocument" or (method == "sendMessage" and str(fields.get("text", "")).startswith("Film ")):
					fields = {**fields, "chat_id": film_chat(fields["chat_id"])}
				return super()._call(method, fields, file)

		renderer = BotOnlyRender(TELEGRAM_API_TOKEN, allowed=render_senders())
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
	renderer.handle(update.to_dict())

async def wake_render_pc(context: ContextTypes.DEFAULT_TYPE):
	if renderer:
		await asyncio.to_thread(render_wake.tick, renderer.dir, renderer.seen, os.getenv("RENDER_PC_MAC"))

async def count(update: Update, context: ContextTypes.DEFAULT_TYPE):
	bot_stats.record(update.effective_user.id, update.message.text)

async def echo(update: Update, context: ContextTypes.DEFAULT_TYPE):
	print(update.message.text.encode('utf-8'))
	await handle_echo(update, context)


if __name__ == '__main__':
	application = ApplicationBuilder().application_class(PandoraApplication).bot(CountingBot(TELEGRAM_API_TOKEN)).build()
	outbox.serve()

	pandora_filter = PandoraFilter()

	# Group -1 sees every text message before the handlers below
	application.add_handler(MessageHandler(filters.TEXT, count), group=-1)
	start_handler = CommandHandler('start', start)
	echo_handler = MessageHandler(pandora_filter & (~filters.COMMAND), echo)
	application.add_handler(start_handler)
	# Before the handlers for commands and files, so a .job goes to the renderer
	start_renderer()
	application.add_handler(MessageHandler(RenderMessage(), render_message))
	application.job_queue.run_repeating(wake_render_pc, interval=60, first=60)
	application.add_handler(CommandHandler('whoami', whoami))
	application.add_handler(CommandHandler('help', help))
	application.add_handler(CommandHandler('users', users))
	application.add_handler(CommandHandler('remind', remind))
	application.add_handler(CommandHandler('reminders', reminder_list))
	application.add_handler(CallbackQueryHandler(reminder_button, pattern=r"^rm:"))
	reminders.publish()
	application.job_queue.run_repeating(reminder_tick, interval=5, first=5)
	application.add_handler(CommandHandler('morning', morning_now))
	application.add_handler(CommandHandler('review', review_now))
	application.add_handler(CommandHandler('lotto', lotto_command))
	application.job_queue.run_repeating(mail_watch, interval=600, first=45)
	application.add_handler(CallbackQueryHandler(mail_button, pattern=r"^em:"))
	application.add_handler(CommandHandler('maile', mails_command))
	application.add_handler(CommandHandler('zadania', tasks_command))
	application.add_handler(CallbackQueryHandler(task_button, pattern=r"^tk:"))
	application.job_queue.run_repeating(task_watch, interval=30, first=15)
	application.add_handler(CallbackQueryHandler(review_button, pattern=r"^rv:"))
	application.add_handler(CallbackQueryHandler(receipt_button, pattern=r"^rc:"))
	application.add_handler(CallbackQueryHandler(duplicate_button, pattern=r"^rd:"))
	application.add_handler(CallbackQueryHandler(photo_button, pattern=r"^ph:"))
	application.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL, photo_or_document))
	application.job_queue.run_daily(send_morning, time=datetime.time(7, 30, tzinfo=ZoneInfo("Europe/Warsaw")))
	application.job_queue.run_daily(send_recap, time=datetime.time(18, 0, tzinfo=ZoneInfo("Europe/Warsaw")), days=(0,))  # 0 = Sunday
	application.add_handler(CommandHandler('tydzien', recap_now))
	application.job_queue.run_daily(year_end, time=datetime.time(18, 0, tzinfo=ZoneInfo("Europe/Warsaw")))
	application.add_handler(CommandHandler('rok', year_now))
	application.add_handler(CommandHandler('vpn', vpn_command))
	application.add_handler(CallbackQueryHandler(access_decision, pattern=r"^(accept|reject|remove):\d+$"))
	application.add_handler(CommandHandler('dashboard', dashboard))
	application.add_handler(CommandHandler('status', status))
	application.add_handler(CommandHandler('piano', piano_songs))
	# Owner's YouTube links go to the piano transcriber instead of the chat
	owner_filter = filters.User(user_id=int(os.getenv("TELEGRAM_OWNER_ID")))
	application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & owner_filter & StrangerAnswer(), name_stranger))
	application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & owner_filter & MailAnswer(), mail_reply))
	application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & owner_filter & AsksReminder(), remind_message))
	application.job_queue.run_repeating(announce_strangers, interval=60, first=30)
	application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & owner_filter & filters.Regex(piano.YOUTUBE_RE), youtube_link))
	application.add_handler(MessageHandler((filters.AUDIO | filters.VOICE) & owner_filter, audio_message))
	application.add_handler(CallbackQueryHandler(piano_button, pattern=r"^pn:"))
	application.job_queue.run_repeating(announce_new_songs, interval=60, first=5)
	application.add_handler(CommandHandler('dieta', diet_command))
	application.add_handler(CommandHandler('posilki', meals_command))
	application.add_handler(CallbackQueryHandler(diet_button, pattern=r"^dt:"))
	for key, at, *_ in diet.MEALS:
		application.job_queue.run_daily(diet_reminder, time=at.replace(tzinfo=diet.TZ), data={"key": key}, name=f"diet-daily:{key}")
	restore_diet_snoozes(application.job_queue)
	application.add_handler(CommandHandler('foto', foto))
	application.add_handler(CommandHandler('tab5', tab5_command))
	application.add_handler(CallbackQueryHandler(tab5_button, pattern=r"^t5:"))
	application.job_queue.run_repeating(tab5_watch, interval=60, first=20)
	application.job_queue.run_repeating(speak_up, interval=600, first=120)
	application.job_queue.run_repeating(other_senders, interval=60, first=40)
	application.job_queue.run_daily(tab5_nightly_update, time=datetime.time(3, 30, tzinfo=ZoneInfo("Europe/Warsaw")))
	application.add_handler(echo_handler)

	application.run_polling()
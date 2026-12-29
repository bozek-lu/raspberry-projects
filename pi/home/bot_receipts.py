"""Telegram side of receipts (receipts.py, banksync.py): photos and PDFs from the owner, the matching bank transaction."""
import asyncio
import datetime
import logging
import os
import random
import tempfile

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import CallbackQueryHandler, ContextTypes, MessageHandler, filters

import banksync
import pandora
import piano
import receipts
from bot_common import download
from bot_renders import may_send_files, save_received
from bot_piano import piano_file
from echo_handler import is_owner

# Caption that sends a photo straight to Pandora's album instead of Paperless
CAT_CAPTIONS = ("kot", "pandora", "pandorka", "🐱", "🐈")

def photo_choice(message_id):
	return InlineKeyboardMarkup([[
		InlineKeyboardButton("🧾 Paragon", callback_data=f"ph:doc:{message_id}"),
		InlineKeyboardButton("🐱 Pandorka", callback_data=f"ph:cat:{message_id}"),
	]])

async def save_cat_photo(context: ContextTypes.DEFAULT_TYPE, file_id):
	name = datetime.datetime.now().strftime("pandorka-%Y%m%d-%H%M%S.jpg")
	try:
		await download(context, file_id, os.path.join(pandora.PHOTO_DIR, name))
	except Exception as e:
		logging.error(f"Saving cat photo failed: {e}")
		return "Telegram nie oddał mi zdjęcia. Wyślij je jeszcze raz."
	return random.choice(pandora.PHOTO_SAVED)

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


def register(application):
	application.add_handler(CallbackQueryHandler(receipt_button, pattern=r"^rc:"))
	application.add_handler(CallbackQueryHandler(duplicate_button, pattern=r"^rd:"))
	application.add_handler(CallbackQueryHandler(photo_button, pattern=r"^ph:"))
	application.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL, photo_or_document))

"""Telegram side of Pandora's mailbox (mails.py, lotto_tickets.py) and of the tasks made from emails (tasks.py)."""
import asyncio
import datetime
import logging
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

import lotto
import lotto_tickets
import mails
import notifications
import pandora
import reminders
import stickers
import tab5
import tasks
from bot_common import owner_id
from bot_receipts import process_receipt
from bot_reminders import add_reminder
from echo_handler import is_owner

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


def register(application):
	owner_filter = filters.User(user_id=owner_id())
	application.job_queue.run_repeating(mail_watch, interval=600, first=45)
	application.add_handler(CallbackQueryHandler(mail_button, pattern=r"^em:"))
	application.add_handler(CommandHandler('maile', mails_command))
	application.add_handler(CommandHandler('zadania', tasks_command))
	application.add_handler(CallbackQueryHandler(task_button, pattern=r"^tk:"))
	application.job_queue.run_repeating(task_watch, interval=30, first=15)
	application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & owner_filter & MailAnswer(), mail_reply))

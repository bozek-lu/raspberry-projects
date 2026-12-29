"""Telegram side of the reminders (reminders.py): /przypomnij, the buttons, the tick every 5 seconds."""
import asyncio
import logging
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

import pandora
import reminders
import stickers
import tab5
from bot_common import owner_id
from echo_handler import is_owner

# ---------- reminders (reminders.py): Telegram and the Tab5, or the Tab5 alone ----------

SNOOZES = ((10, "10 min"), (60, "1 godz."))
REMIND_HOW = (
	"Powiedz mi tak:\n"
	"/przypomnij za 20 minut wyjąć pranie\n"
	"/przypomnij jutro 9:00 zadzwonić do dentysty\n"
	"/przypomnij w piątek kupić mi lepszą karmę (bez godziny: w porannej wiadomości)\n"
	"/przypomnij tab5 18:30 podlać kwiaty (tylko na ekranie Tab5)\n"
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
			await query.edit_message_text(f"🗑️ Usunięte: {r['text']}\n/przypomnienia – reszta listy")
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


def register(application):
	owner_filter = filters.User(user_id=owner_id())
	application.add_handler(CommandHandler(['przypomnij', 'remind'], remind))
	application.add_handler(CommandHandler(['przypomnienia', 'reminders'], reminder_list))
	application.add_handler(CallbackQueryHandler(reminder_button, pattern=r"^rm:"))
	reminders.publish()
	application.job_queue.run_repeating(reminder_tick, interval=5, first=5)
	application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & owner_filter & AsksReminder(), remind_message))

import asyncio
import datetime
import logging
import os
import random
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TelegramError
from telegram.ext import Application, ApplicationBuilder, CallbackQueryHandler, CommandHandler, ContextTypes, ExtBot, MessageHandler, filters

import access
import bot_mails
import bot_piano
import bot_receipts
import bot_reminders
import bot_renders
import bot_stats
import bot_tab5
import diet
import lotto
import morning
import network_watch
import notifications
import outbox
import pandora
import pi_status
import recap
import review
import stickers
import vpn
import year_review
from bot_common import owner_id
from bot_receipts import retry_receipts
from echo_handler import PandoraFilter, handle_echo, is_allowed, is_owner, request_access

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

async def show_on_tab5(update):
	"""What the owner and the people with access write to her pops up on the Tab5. Strangers cannot put words on that screen."""
	try:
		if isinstance(update, Update) and update.message and update.effective_user and update.effective_chat.type == "private" and is_allowed(update):
			await asyncio.to_thread(outbox.received, update.message, "" if is_owner(update) else update.effective_user.first_name)
	except Exception as e:
		logging.warning(f"Not shown on the Tab5: {type(e).__name__}: {e}")

class PandoraApplication(Application):
	# What she sends while handling a message or a tap is an answer; the rest she started herself (outbox.answering)
	async def process_update(self, update):
		token = outbox.answering.set(True)
		message = getattr(update, "effective_message", None)
		await show_on_tab5(update)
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
		await context.bot.send_message(user_id, "Mój człowiek mówi, że jesteś w porządku. Napisz /pomoc, pokażę ci, co umiem (jak będę miała ochotę).")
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

async def whoami(update: Update, context: ContextTypes.DEFAULT_TYPE):
	await update.message.reply_text(f"Twoje ID: {update.effective_user.id}")

async def help(update: Update, context: ContextTypes.DEFAULT_TYPE):
	text = (
		"Mrrr. Oto, co umiem (kiedy mi się chce):\n\n"
		"roll – rzut kostką\n"
		"pandorka – losowe zdjęcie Pandory\n"
		"/moje_id – twoje ID"
	)
	if is_owner(update):
		text += (
			"\n\nTylko dla właściciela:\n"
			"zwykła wiadomość albo ?pytanie – pogadaj ze mną, zapytaj o wydatki, paragony, pogodę, pianino, posiłki, przypomnienia albo stan domu\n"
			"!komenda – polecenie na Raspberry Pi\n"
			"/status – stan Raspberry Pi\n"
			"/foto – zdjęcie z kamery Tab5 (przycisk 🐱 zapisze je do albumu)\n"
			"/tab5 – stan Tab5 i jego wersja, /tab5 aktualizuj – zainstaluj najnowszą wersję (sama robię to w nocy)\n"
			"/panel – linki do panelu\n"
			"/osoby – kto ma dostęp do Pandory\n"
			"/przypomnij za 20 minut tekst – przypomnienie tutaj i na Tab5 (też 18:30, jutro 9:00; sam dzień = rano)\n"
			"/przypomnij tab5 18:30 tekst – tylko na ekranie Tab5\n"
			"„przypomnij mi za godzinę…” – to samo zwykłą wiadomością\n"
			"/przypomnienia – lista przypomnień i usuwanie\n"
			"/poranek – poranna wiadomość teraz\n"
			"/tydzien – podsumowanie tygodnia teraz (sama wysyłam je w niedzielę o 18:00)\n"
			"/rok – podsumowanie roku (od 1 grudnia do końca stycznia, samo przychodzi 31 grudnia)\n"
			"/vpn – internet przez dom, gdy jesteś w obcym Wi-Fi\n"
			"odpowiedź na „Obcy w sieci” – nazwa dla tego urządzenia\n"
			"/kategorie – sprawdź kategorie ostatnich wydatków\n"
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
			"/pianino – lista piosenek, /pianino kolejka – co czeka na spisanie nut, /pianino komputer – jak spisać nuty na komputerze"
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
	s = pi_status.in_polish(pi_status.status())
	text = (
		f"🍓 Mój ciepły kamyk:\n"
		f"Temperatura: {s['temp']}\n"
		f"Zasilanie: {s['power']}\n"
		f"Działa od: {s['uptime']}\n"
		f"Wolne miejsce: {s['disk_free']}\n"
		f"Kontenery: {s['containers']}"
	)
	if s['stopped']:
		text += f"\nZatrzymane: {', '.join(s['stopped'])}"
	await update.message.reply_text(text)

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
	# The first handler that fits a message gets it, so the order matters: renders before files, chat (echo) last
	bot_renders.register(application)
	application.add_handler(CommandHandler(['moje_id', 'whoami'], whoami))
	application.add_handler(CommandHandler(['pomoc', 'help'], help))
	application.add_handler(CommandHandler(['osoby', 'users'], users))
	application.add_handler(CommandHandler(['poranek', 'morning'], morning_now))
	application.add_handler(CommandHandler(['kategorie', 'review'], review_now))
	application.add_handler(CommandHandler('lotto', lotto_command))
	application.add_handler(CallbackQueryHandler(review_button, pattern=r"^rv:"))
	bot_receipts.register(application)
	application.job_queue.run_daily(send_morning, time=datetime.time(7, 30, tzinfo=ZoneInfo("Europe/Warsaw")))
	application.job_queue.run_daily(send_recap, time=datetime.time(18, 0, tzinfo=ZoneInfo("Europe/Warsaw")), days=(0,))  # 0 = Sunday
	application.add_handler(CommandHandler('tydzien', recap_now))
	application.job_queue.run_daily(year_end, time=datetime.time(18, 0, tzinfo=ZoneInfo("Europe/Warsaw")))
	application.add_handler(CommandHandler('rok', year_now))
	application.add_handler(CommandHandler('vpn', vpn_command))
	application.add_handler(CallbackQueryHandler(access_decision, pattern=r"^(accept|reject|remove):\d+$"))
	application.add_handler(CommandHandler(['panel', 'dashboard'], dashboard))
	application.add_handler(CommandHandler('status', status))
	owner_filter = filters.User(user_id=int(os.getenv("TELEGRAM_OWNER_ID")))
	application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND & owner_filter & StrangerAnswer(), name_stranger))
	bot_mails.register(application)
	bot_reminders.register(application)
	application.job_queue.run_repeating(announce_strangers, interval=60, first=30)
	bot_piano.register(application)
	application.add_handler(CommandHandler('dieta', diet_command))
	application.add_handler(CommandHandler('posilki', meals_command))
	application.add_handler(CallbackQueryHandler(diet_button, pattern=r"^dt:"))
	for key, at, *_ in diet.MEALS:
		application.job_queue.run_daily(diet_reminder, time=at.replace(tzinfo=diet.TZ), data={"key": key}, name=f"diet-daily:{key}")
	restore_diet_snoozes(application.job_queue)
	bot_tab5.register(application)
	application.add_handler(echo_handler)

	application.run_polling()

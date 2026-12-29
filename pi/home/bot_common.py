"""What the bot_*.py files share: the owner's id and downloads from Telegram."""
import os

from telegram.ext import ContextTypes

# Telegram's default 5 s is too short for fetching photos from a Pi now and then
FILE_TIMEOUT = 60

async def download(context: ContextTypes.DEFAULT_TYPE, file_id, path):
	file = await context.bot.get_file(file_id, read_timeout=FILE_TIMEOUT)
	await file.download_to_drive(path, read_timeout=FILE_TIMEOUT)

def owner_id():
	return int(os.getenv("TELEGRAM_OWNER_ID"))

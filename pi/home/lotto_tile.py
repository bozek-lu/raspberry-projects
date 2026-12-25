from dotenv import load_dotenv

import lotto

# Writes the Homepage "Lotto" tile data (cron at 7:00 and 23:00; the bot also does it after a new ticket or a checked draw)
load_dotenv("/home/lbx/.env")
lotto.write_tile()

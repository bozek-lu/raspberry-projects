# raspberry-projects

Code and config for **homepi**, a Raspberry Pi 4 home server reachable over Tailscale, plus Mac/PC-side helpers.

homepi runs **Pandora** (a Telegram bot for piano songs, receipts, meal reminders and alerts), a Homepage
dashboard, Home Assistant, Actual budget with bank sync, Paperless for receipts, Vaultwarden, a piano
tutor for the iPad and nightly encrypted backups. Its always-on screen is an M5Stack Tab5 running the
firmware from [tab5](https://github.com/bozek-lu/tab5).

![Tab5 showing homepi](https://raw.githubusercontent.com/bozek-lu/tab5/main/docs/dashboard-landscape.png)

| Path | What |
| --- | --- |
| `pi/home/` | Mirror of tracked files in `/home/lbx` on the Pi: Pandora Telegram bot, dashboard helpers, compose files, Homepage config, Home Assistant YAML |
| `pi/home/tele-bot.py`, `pi/home/bot_*.py` | Pandora's Telegram side: `tele-bot.py` starts her and has the small commands, each `bot_*.py` has the messages and buttons of one feature and adds them in `register()`. The order of those calls matters, the first handler that fits gets the message |
| `pi/home/backup/` | Nightly restic backup to Google Drive (see `restore.md`) |
| `pi/home/server/diun/` | Telegram alerts when container images have updates |
| `pi/home/server/paperless/` | Paperless-ngx for receipts and documents (tailnet only, `:8444`); one-time `setup.sh` |
| `pi/home/network_watch.py` | Alert about a device the network scan (`network_devices.py`) sees for the first time; answer it with a name to save it |
| `pi/home/reminders.py` | Reminders for a day (morning message) or a time (Telegram and the Tab5, or only the Tab5), see below |
| `pi/home/outbox.py` | Keeps everything Pandora sends to the owner and hands it to the Tab5 (`:8100`), see below |
| `pi/home/chatter.py` | Pandora's own remarks on the Tab5, at most 5 a day, see below |
| `pi/home/stickers.py`, `pi/home/pandora_art/` | Pixel-art stickers: one for each command and for whatever she starts herself, at most one every 10 minutes in chat. The same pictures are the dashboard's icons (`server/homepage/pandora/`). All made by the tab5 repository's `scripts/pandora_art.py` (`stickers`, `web`) |
| `pi/home/home_data.py` | Read-only lookups for the owner's chat with Pandora: spending, documents, weather, piano, meals, reminders, home, see below |
| `pi/home/recap.py` | Sunday 18:00 recap: spending, piano practice, home, reminders and expected bills (`/tydzien`) |
| `pi/home/year_review.py` | Year in review, open from 1 December to 31 January: `year.json` for the Tab5, `/rok` and 31 December 18:00 in Telegram; money from `server/actual/bank-sync/year.mjs` |
| `pi/home/vpn.py` | Browsing through home: is homepi ready as a Tailscale exit node (`/vpn`) |
| `pi/home/receipts.py` | Photos/PDFs sent to Pandora go to Paperless and get linked to the matching Actual transaction |
| `pi/home/piano.py`, `pi/home/server/piano/` | Piano songs for the EZ-310 tutor ([piano-tutor](https://github.com/bozek-lu/piano-tutor)), see below; song server on `:8095` for the Tab5 |
| `pi/home/server/piano/tutor/` | Piano tutor for the iPad: page, practice stats, song library (`:8096`, tailnet `:8445`), see below |
| `tools/piano-convert.py` | Converts the Pi's piano queue on a Mac/PC (`--install`: in the background, automatically) |
| `tools/pandora-tasks.py` | Lets Claude Code on a Mac/PC work on the tasks Pandora queued from her emails, see below |
| `pi/sync-filter.txt` | What gets synced; secrets and data are excluded |
| `pi/home/server/tab5/` | Tailnet pass-through to the [Tab5 dashboard](https://github.com/bozek-lu/tab5) (`:8097`, tailnet `:8446`), see below |
| `claude-usage-push/` | Mac launchd job pushing Claude usage to the Pi |

## Piano songs (Pandora)

- **YouTube link or audio file** -> Pandora downloads it into the queue (`~/server/piano/queue`, 16 kHz WAV)
  and asks how to write down the notes:
  - 💻 accurately on a computer (first choice): the item goes to `queue/computer.json` and a Mac/PC running
    `tools/piano-convert.py --watch` picks it up within 30 s (ByteDance model; a 7:25 song took 2 min on a PC CPU)
  - last resort on the Pi: ⚡ fast (Spotify basic-pitch, about the song's length, rough, ~60% note agreement)
    or 🎯 accurate (ByteDance, about 20x the song's length)
- **MIDI file** -> straight into the songs.
- Songs get the right hand on channel 1 and the left on channel 2 (EZ-310 light channels), notes folded
  into the keyboard's 61 keys. Pandora sends each finished song; the Tab5 reads `http://homepi.local:8095/songs.json`.
- `/pianino` lists songs, `/pianino kolejka` the queue (with convert / delete buttons).

### Converting on a Mac/PC

`tools/piano-convert.py` (own Python environment in `~/.cache/piano-convert`, ssh key login to the Pi):

- `--install` once per computer: starts `--watch` at login (Windows: `HKCU\...\Run` value `PianoConvert`,
  macOS: LaunchAgent `lu.piano-convert`) and right away; `--uninstall` removes it. Log: `~/.cache/piano-convert/worker.log`.
- `--watch` checks in with the Pi every 30 s (`queue/.worker-<host>`, shown online in the tutor), claims one item
  (`queue/.claim-<id>`), converts it, registers the song; a failure lands in `queue/<id>.computer-error`.
- Without options it converts the whole queue once and stops; `--list` shows it.
- GPU: the environment gets CPU torch. For an NVIDIA GPU install the CUDA build into it, e.g.
  `~/.cache/piano-convert/venv/Scripts/python -m pip install --force-reinstall torch --index-url https://download.pytorch.org/whl/cu128`.

## Piano tutor (tablet)

`server/piano/tutor/`: `server.py` (Python standard library, systemd unit `piano-tutor.service`, port 8096)
serves `index.html`, the songs and a small API. Addresses: `http://homepi.local:8096` (LAN) and
`https://homepi.<tailnet>.ts.net:8445` (tailnet, `tailscale serve --bg --https=8445 http://127.0.0.1:8096`).

The EZ-310 plugs into the **tablet** (USB-B to USB-C/Lightning cable or Apple camera adapter); the page does the
tutoring in the browser with Web MIDI: lights the next notes on the light channels (1 = right, 2 = left), reads
key presses, waits for the right keys ("Wait for me") or plays in time at a chosen tempo ("Play along").

- iPad Safari has no Web MIDI: open the page in the free **Web MIDI Browser** app. Chrome/Edge on a computer or
  Android need the https address.
- Options (⚙): Guide sound (lit notes muted with CC7 = 0 on channels 1/2 otherwise), Other hand (the hand you
  are not practising, on channel 3), Count-in (4 GM wood-block clicks on channel 10), Speed up (+5% tempo after a
  Play along run with 90% right, up to 100%). A / B on the bottom bar repeat a part of the song.
- ♫ Notes (top bar, on by default, remembered): sheet music above the falling notes, like Flowkey. Grand
  staff drawn from the same MIDI (right hand treble, left hand bass), scrolling past a playhead; the notes to
  play next take the hand colours, played ones dim. Note times are rounded to 1/16 at the file's tempo and
  time signature; sharps only, no rests or ties. Converted songs keep the transcriber's default 120 BPM, so
  their bar lines don't match the real beat and fast repeated notes show as 16ths.
- ☰ Songs: practice minutes (today, week, streak, last 4 weeks); search YouTube by song name ("Piano versions"
  adds "piano") or paste a link, or upload a MIDI/audio file (same code as Pandora: `~/piano.py` and the
  transcriber); 🎯 Accurate sends it to a computer, "Pi…" reveals the Pi buttons; the queue shows which computer
  is online and converting; rename/delete use in-page dialogs (in-app browsers ignore `confirm()`/`prompt()`).
- Practice sessions go to `~/server/piano/practice.json` (time counts while playing; in Wait for me only with a
  key press in the last 20 s). The Homepage tile (top "Raspberry Pi" section) reads `/api/stats`.
- On the keyboard: Function 041 Light Guide On, 042/043 light channels 1/2 (defaults).
- `deploy.sh` restarts the service when `server.py` or the unit changes; `index.html` needs only a page reload.
  The unit has `KillMode=process`, so a restart leaves a running Pi conversion alone.
- Homepage `custom.js`: opened as `homepi.local` (LAN), dashboard links point to the LAN host (plain-http services,
  tutor on `:8096`); Actual, Vaultwarden and Paperless stay on the Tailscale https addresses.

## Tab5 dashboard

The [tab5](https://github.com/bozek-lu/tab5) firmware reads what this Pi collects, and the Pi shows and
relays the Tab5:

```mermaid
flowchart LR
    subgraph pi["homepi: Raspberry Pi 4 (this repo)"]
        status["pi_status.py<br/>/status/*.json"]
        glances["Glances API"]
        songs["Piano song server :8095"]
        homepage["Homepage dashboard"]
        proxy["Tab5 proxy :8097<br/>tailnet :8446"]
        pandora["Pandora Telegram bot"]
    end
    tab5["Tab5 (tab5 repo)<br/>tab5.local"]
    gh["GitHub Actions<br/>release firmware-latest"]
    phone["Phone / laptop<br/>at home or on Tailscale"]

    status -- "status, weather, budget, diet,<br/>Lotto, receipts, devices" --> tab5
    glances -- "CPU, memory, containers" --> tab5
    songs -- "songs.json" --> tab5
    tab5 -- "status.json: battery, Wi-Fi, camera" --> status
    status -- "tab5.json" --> homepage
    tab5 -- "events.json: camera watched,<br/>battery low, restarts, updates" --> pandora
    pandora -- "notifications.json<br/>(Alerts pill)" --> tab5
    pandora -- "Telegram alerts, /foto, /tab5" --> phone
    pandora -- "POST /update at 03:30<br/>when newer" --> tab5
    gh -- "tab5.bin over HTTPS" --> tab5
    homepage -- "Tab5 tile link" --> phone
    phone -- "view-only screen, live camera" --> proxy
    proxy --> tab5
```

- `pi_status.py` writes `/status/*.json` every minute (status, weather, budget, diet, Lotto, receipts,
  devices); the Tab5 reads them, plus Glances and `:8095/songs.json`.
- It also reads `http://tab5.local/status.json` into `tab5.json` for the Homepage **Tab5** tile.
- `server/tab5/proxy.py` (service `tab5-proxy`, :8097) passes the Tab5's own page through to the tailnet at
  `https://homepi.<tailnet>.ts.net:8446` (`tailscale serve --bg --https=8446 http://127.0.0.1:8097`): its live
  screen (view-only) and front camera, streamed as it arrives. The camera needs no key, only the LAN and the
  tailnet reach it; the Tab5 turns red while someone watches and can be locked only on the device.
- Homepage `custom.js` points the Tab5 tile at `http://tab5.local/` when the dashboard is opened at home.
- `tab5.py` + Pandora (`tele-bot.py`): every minute Pandora reads the Tab5's numbered events
  (`/events.json?after=N`, kept on its SD card) into `~/server/tab5/events.jsonl`, sends the important
  ones to Telegram (camera watched and by whom, unlocked, battery low, crash, update, Tab5 offline for
  10 minutes) and lists the last 24 hours, plus ongoing Pi trouble (stopped containers, undervoltage), in
  `notifications.json` (`notifications.py`), which the Tab5 shows as its Alerts pill and panel.
- `/foto` takes a photo with the Tab5's camera (kept in `~/server/tab5/photos`, button 🐱 copies it to the
  cat album); refused while the camera is locked on the Tab5.
- `/tab5` shows the Tab5's state and firmware; at 03:30 Pandora installs the newest GitHub release
  (`firmware-latest`) when it is newer than what runs (`POST /update`; the Tab5 downloads it itself), and
  `/tab5 update` does it now.
- **Questions about home** (`home_data.py`): ask in plain words, like "ile wydałem na jedzenie w tym miesiącu?" or
  "będzie jutro padać?". Claude Code starts the file as a local MCP server and gets only its lookups: no shell, files or web, and
  nothing that writes. Sums are computed in Python. It works only in the owner's private chat; in a group she has no data.
  What a lookup returns goes to Claude. Reminders meant only for the Tab5 are left out, she just says how many there are.
  Test one without Claude: `~/.venvs/telebot/bin/python home_data.py spending '{"group_by": "category"}'`.
- **Emails** (`mails.py`): Pandora has a mailbox of her own, and the owner's mail forwards chosen senders to it. A Google Apps
  Script there (`gmail/Code.gs`) lists the emails and hands them over by id. It does not know what they are for, so a new kind
  of email needs a change only in `mails.py`. Every 10 minutes she reads the new ones. Senders in `HANDLERS` have their own code
  (lotto.pl); for the others Claude gets the text and says what it is. She sends a summary and puts attached receipts and bills into
  Paperless and the budget. Every email gets buttons: a reminder, its PDFs to Paperless, the full text (without links), a task
  for a computer, and a rule for the sender (skip, only a silent message, PDFs always to Paperless). When she has nothing ready
  for an email she says so and asks. A reply to her message with a time ("jutro 9:00") is a reminder, any other reply is a task.
  Spam is only mentioned, Claude reads it when the owner says so. `/maile`: the newest emails and the rules.
- **Tasks for a Mac or PC** (`tasks.py`, `/zadania`): what she cannot do with an email waits in a queue for Claude Code on a
  computer, see [Tasks for a computer](#tasks-for-a-computer).
- **Files from other people**: documents and photos from the people in `TELEGRAM_FILE_SENDERS` (Telegram IDs, they also need access)
  land in `~/telegram-files/<id>/`, and the owner gets a message. She never opens, unpacks or runs them.
- **Renders on a PC with an RTX card** (`render_modul.py`, `render_wake.py`, `render_progress.py`): the owner and the people in
  `TELEGRAM_RENDER_SENDERS` send a signed `.job`, a worker on the PC fetches it from port `:8765`, renders it in Blender, and she
  sends the film to the first of those people. A sleeping PC gets a Wake-on-LAN packet (`RENDER_PC_MAC`). When somebody else orders
  a render, the owner gets one message that is edited every 15 seconds: progress, pause, PC asleep, failed, done. `/render` lists the
  commands. A job is a Python script that runs under the PC user's account, so only people you trust belong on that list. The
  keys (`siec_klucz.txt`, `klucz.txt`) stay out of git.
- **Lotto tickets** (`lotto_tickets.py`): lotto.pl emails every order, and `mails.py` passes those on. After each draw she sends the
  hits and the prize for every set, Lotto and Plus. `/lotto`, the Homepage tile, the Tab5 and questions in chat use the same
  tickets (`~/pandora_lotto_tickets.json`). Other games are not checked, she says so once per order.
- **Reminders** (`reminders.py`): `/przypomnij za 20 minut wyjąć pranie`, `/przypomnij jutro 9:00 ...`, or a plain
  "przypomnij mi za godzinę ...". With a time they ring in Telegram and on the Tab5; `/przypomnij tab5 18:30 ...`, "tylko na tab5"
  or the button under Pandora's answer keeps one on the Tab5 only. With just a day they come in the morning message (Tab5 only: 7:30).
  Done or Snooze in one place clears the other. `reminders.json` gives the Tab5 the coming ones ahead of time; `/przypomnienia` lists and deletes.
- **Pandora on the Tab5** (`outbox.py`, inside the bot, `:8100`): the last 1000 messages to the owner with their edits and
  deletions, in `~/server/tab5/messages.json`, photos in `sent_photos/` (60 kept). Diun and the backup script report theirs to
  `POST /sent`, Uptime Kuma's are read from its database. The answers contain the balance and receipts, so only the Tab5's
  address and homepi itself get them, everyone else a 403. Values of tokens and passwords from `.env` are blanked.
  What the owner and people with access write to her privately pops up there too, in a bubble (`received()`): in memory only,
  for 2 minutes. Never from strangers, groups or edits.
  Needs Pillow in the bot's venv (`~/.venvs/telebot/bin/pip install pillow`).
- **Remarks** (`chatter.py`): between 8:30 and 21:30 she comments on rain, piano practice, the budget and the like, only on the
  Tab5. At most 5 a day, 2 hours apart, worded by Claude. Never the balance. `python chatter.py` prints one as a test.
- **Walkie-talkie** (`server/tab5/talk.py`, service `tab5-talk`, page `talk.html`, Homepage tile "Talk to the
  Tab5"): hold the button (or the space bar) in the browser and the Tab5 plays it; hold Talk on the Tab5 and
  the page plays it. One speaker at a time. The Tab5 opens its microphone only while a finger holds Talk on
  its screen, so nothing can listen in remotely. The Tab5 connects to the relay (:8099) only while a page is
  open or someone presses Talk; if nobody has the page open then, Pandora says so on Telegram.
  - Browsers allow the microphone only over HTTPS: `https://homepi.<tailnet>.ts.net:8447`
    (`tailscale serve --bg --https=8447 http://127.0.0.1:8098`), or at home without Tailscale
    `https://homepi.local:8448`. The second uses its own CA (`talk-cert.sh`, limited to `homepi.local`): install
    `https://homepi.<tailnet>.ts.net:8447/ca.crt` once on each device.
- The Homepage Tab5 tile also shows the camera: Locked, Unlocked, or On while someone watches.

## Tasks for a computer

`tools/pandora-tasks.py` takes the tasks that Pandora queued from her emails. `install` once per computer starts it at login
(`uninstall` undoes it), then the buttons in Telegram show that computer, 🟢 while it is awake. It needs Claude Code signed in
(`claude auth login`), Python 3.10+, git with gitleaks, and `HOMEPI_SSH` in `.env.local`.

- **🛠️ Teach**: Claude Code changes Pandora's code in a separate worktree of `origin/main`. The result is a local branch
  `pandora/<id>` on that computer. Nothing is pushed or installed; review it (`git diff main...pandora/<id>`), merge, deploy.
- **📝 Once**: Claude reads the email with its attachments and writes back, for example a draft of a reply. She sends nothing.
- **🙋 By hand**: nobody takes it. `list`, `show ID` (saves the email to a folder) and `finish ID TEXT` are for that.

A stranger wrote the email, so Claude Code runs with `--restricted`: no shell, no web, no MCP servers, files only in the worktree
and the folder of that task. The script never runs the code it wrote, and warns when addresses or numbers from the email
ended up in it. Emails are deleted from the computer after the task. Log: `~/.cache/pandora-tasks/worker.log`.

## Workflow

Edit here, commit, push, then deploy:

```bash
git commit -am "..." && git push
./deploy.sh           # committed + pushed code -> Pi, restarts what changed
./pi-sync.sh pull     # if you edited files directly on the Pi: Pi -> repo, then commit
```

`deploy.sh` refuses to run with uncommitted or unpushed changes, and stops if files on the Pi
were edited since the last deploy (commit hash kept in `~/.deployed_commit` on the Pi).
It restarts Pandora when bot scripts change, runs `docker compose up -d` for changed compose files,
and reloads the backup timer when its units change. It never deletes files on the Pi.

## Secrets

Nothing secret is committed. Real values live only on the Pi:

- `~/.env` - Telegram, Claude, Lotto tokens (bot + scripts read env vars); `LOTTO_MAIL_URL` and `LOTTO_MAIL_KEY`: the script in Pandora's mailbox (all of its emails, not only Lotto)
- `~/server/actual/bank-sync/.env` `ACTUAL_ACCOUNT`: the everyday account's name in Actual (it names the bank)
- `~/.env` private settings, read by `pi/home/private_settings.py`: `OWNER_NAME` (Pandora's persona),
  `HOMEPI_TAILNET` (the Pi's Tailscale name for HTTPS links), `HOME_LATITUDE` / `HOME_LONGITUDE` / `HOME_PLACE`
  (forecast location, city level)
- `~/server/homepage/secrets.env` `HOMEPAGE_VAR_TAILNET`, and `HOMEPI_TAILNET` in `~/server/paperless/.env` and
  `~/server/vaultwarden/.env`: the same Tailscale name for the Homepage links and the compose files
- `.env.local` in this repo on each computer (git-ignored, template `.env.example`): `HOMEPI_SSH`, the Pi's
  address for `deploy.sh`, `pi-sync.sh`, `claude-usage-push` and `tools/piano-convert.py`

The repo is public: no names, home location, Tailscale name or LAN addresses in it. `homepi.<tailnet>.ts.net`
in the docs stands for the real name.
- `~/server/*/.env`, `~/server/homepage/secrets.env`, `~/homeassistant/secrets.yaml`
- `~/server/actual/bank-sync/organize.local.json` - names used by `organize.mjs` (git-ignored)
- `/etc/homepi-backup/` - restic password, rclone (Google Drive) config

Guards: `.gitignore`, a gitleaks pre-commit hook (`git config core.hooksPath .githooks`,
needs `brew install gitleaks`) with extra rules in `.gitleaks.toml`, and a gitleaks GitHub Action.

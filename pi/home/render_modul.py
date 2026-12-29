"""Render module for an existing Telegram bot (Raspberry Pi, Python 3.7+, standard library only).
It does not poll Telegram itself: the bot passes updates to Render.handle(). Files for the render PC are served on the local network; every request is signed.
    from render_modul import Render
    render = Render(TOKEN, allowed=[123456789])      # Telegram user ids that may send jobs
    render.handle(update_as_dict)                    # True = it was a render command or a job file"""
import hashlib, hmac, io, json, os, re, threading, time, urllib.request, uuid, zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
NAME = re.compile(r"[A-Za-z0-9_-]{1,60}"); PART = 45 * 1024 * 1024
HELP = "/render_status - postep\n/render_podglad - ostatnia klatka\n/render_pauza i /render_wznow\n/render_anuluj - kasuje zlecenia\nZlecenie: przeslij plik .job"
def sign(key, method, path, ts, sha): return hmac.new(key, "\n".join((method, path, ts, sha)).encode(), hashlib.sha256).hexdigest()
def file_sha(p):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    return h.hexdigest()
class Render:
    def __init__(self, token, allowed, port=8765, folder=None, key_file=None, api="https://api.telegram.org"):
        here = os.path.dirname(os.path.abspath(__file__)); self.dir = folder or os.path.join(here, "render_dane"); self.token, self.api, self.allowed, self.seen = token, api, list(map(int, allowed)), 0
        with open(key_file or os.path.join(here, "siec_klucz.txt")) as f: self.key = f.read().strip().encode()
        for d in ("zlecenia", "wyniki"): os.makedirs(os.path.join(self.dir, d), exist_ok=True)
        outer = self
        class H(BaseHTTPRequestHandler):
            timeout = 120
            def log_message(self, *a): pass
            def do_GET(self): outer._http(self, "GET")
            def do_PUT(self): outer._http(self, "PUT")
        self.server = ThreadingHTTPServer(("0.0.0.0", port), H); self.server.daemon_threads = True; self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start(); threading.Thread(target=self._sender, daemon=True).start()
    def p(self, *a): return os.path.join(self.dir, *a)
    # ---------------- Telegram
    def _call(self, method, fields, file=None):
        b = uuid.uuid4().hex; body = io.BytesIO()
        for k, v in fields.items(): body.write(f'--{b}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
        if file: body.write(f'--{b}\r\nContent-Disposition: form-data; name="{file[0]}"; filename="{file[1]}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode()); body.write(file[2]); body.write(b"\r\n")
        body.write(f"--{b}--\r\n".encode()); r = urllib.request.Request(f"{self.api}/bot{self.token}/{method}", body.getvalue(), {"Content-Type": f"multipart/form-data; boundary={b}"})
        with urllib.request.urlopen(r, timeout=600) as q: return json.load(q)["result"]
    def say(self, chat, text): self._call("sendMessage", {"chat_id": chat, "text": text})
    def _names(self): return sorted(f[:-5] for f in os.listdir(self.p("zlecenia")) if f.endswith(".json"))
    def handle(self, update):
        m = update.get("message") or {}; user = (m.get("from") or m.get("from_user") or {}).get("id"); chat = (m.get("chat") or {}).get("id"); doc = m.get("document") or {}; cmd = (m.get("text") or "").split("@")[0].split(" ")[0].lower()
        mine = cmd == "/render" or cmd.startswith("/render_") or str(doc.get("file_name", "")).endswith(".job")
        if not mine: return False
        if cmd == "/render_id": threading.Thread(target=self._safe, args=(chat, cmd, {}), daemon=True).start(); return True      # tells anyone only their own id
        if user not in self.allowed: return True      # silently ignored
        threading.Thread(target=self._safe, args=(chat, cmd, doc), daemon=True).start(); return True
    def _safe(self, chat, cmd, doc):
        try: self._do(chat, cmd, doc)
        except Exception as e:
            try: self.say(chat, f"Render: cos poszlo nie tak ({type(e).__name__})")   # no details: an error text could contain the bot token
            except Exception: pass
    def _do(self, chat, cmd, doc):
        if doc: return self._job(chat, doc)
        if cmd == "/render_id": return self.say(chat, f"Twoje ID: {chat}")
        if cmd == "/render_status":
            q = self._names(); t = time.time() - self.seen; st = open(self.p("status.txt"), encoding="utf-8").read().strip() if os.path.exists(self.p("status.txt")) else ""
            self.say(chat, ("Komputer nie odpowiada (wylaczony lub uspiony)" if t > 120 else st or "Komputer gotowy") + (f"\nZlecenia: {', '.join(q)}" if q else "\nBrak zlecen") + ("\nPAUZA wlaczona" if os.path.exists(self.p("PAUZA.txt")) else ""))
        elif cmd == "/render_podglad":
            if os.path.exists(self.p("podglad.png")):
                with open(self.p("podglad.png"), "rb") as f: self._call("sendPhoto", {"chat_id": chat}, ("photo", "podglad.png", f.read()))
            else: self.say(chat, "Nie ma jeszcze zadnej klatki")
        elif cmd == "/render_pauza": open(self.p("PAUZA.txt"), "w").close(); self.say(chat, "Wstrzymane")
        elif cmd == "/render_wznow":
            if os.path.exists(self.p("PAUZA.txt")): os.remove(self.p("PAUZA.txt"))
            self.say(chat, "Wznowione")
        elif cmd == "/render_anuluj": q = self._names(); [self._drop(n) for n in q]; self.say(chat, "Anulowane: " + (", ".join(q) or "nic nie bylo"))
        else: self.say(chat, HELP)
    def _drop(self, n):
        for x in (".json", ".zip", ".chat"):
            if os.path.exists(self.p("zlecenia", n + x)): os.remove(self.p("zlecenia", n + x))
    def _job(self, chat, doc):
        if doc.get("file_size", 0) > 20 * 1024 * 1024: return self.say(chat, "Plik jest za duzy (limit bota to 20 MB)")
        path = self._call("getFile", {"file_id": doc["file_id"]})["file_path"]
        with urllib.request.urlopen(f"{self.api}/file/bot{self.token}/{path}", timeout=300) as q: data = q.read(21 * 1024 * 1024)
        n = self._accept(data, str(chat)); self.say(chat, (f"Przyjete: {n}. Postep: /render_status" + ("" if time.time() - self.seen < 120 else "\nKomputer jest teraz wylaczony lub uspiony, zacznie po wlaczeniu.")) if n else "To nie jest poprawny plik zlecenia")
    def _accept(self, data, chat):
        try:
            z = zipfile.ZipFile(io.BytesIO(data)); js = [i for i in z.infolist() if i.filename.endswith(".json")]; n = js[0].filename[:-5]
            assert len(js) == 1 and NAME.fullmatch(n) and sorted(z.namelist()) == [n + ".json", n + ".zip"] and sum(i.file_size for i in z.infolist()) < 40 * 1024 * 1024
            desc, pack = z.read(n + ".json"), z.read(n + ".zip"); assert json.loads(desc)["sha256"] == hashlib.sha256(pack).hexdigest()
        except Exception: return None
        with open(self.p("zlecenia", n + ".zip"), "wb") as f: f.write(pack)
        with open(self.p("zlecenia", n + ".chat"), "w") as f: f.write(chat)
        with open(self.p("zlecenia", n + ".tmp"), "wb") as f: f.write(desc)
        os.replace(self.p("zlecenia", n + ".tmp"), self.p("zlecenia", n + ".json")); return n
    def _sender(self):
        """finished films -> Telegram, in parts of 45 MB"""
        while True:
            time.sleep(5)
            for f in sorted(os.listdir(self.p("wyniki"))):
                if not f.endswith(".gotowe"): continue
                n = f[:-7]
                try:
                    with open(self.p("wyniki", f)) as q: st = json.load(q)
                    if st["chat"] == "siec":      # sent over the network: tell the user, the film waits to be fetched
                        if not st["wyslane"]:
                            self.say(self.allowed[0], f"Film {n} gotowy, czeka na pobranie"); st["wyslane"] = 1
                            with open(self.p("wyniki", f), "w") as q: json.dump(st, q)
                        continue
                    mp4 = self.p("wyniki", n + ".mp4"); size = os.path.getsize(mp4); k = (size + PART - 1) // PART
                    while st["wyslane"] < k:
                        i = st["wyslane"]
                        with open(mp4, "rb") as q: q.seek(i * PART); part = q.read(PART)
                        self._call("sendDocument", {"chat_id": st["chat"], "caption": f"{n} {i + 1}/{k}", "disable_content_type_detection": "true"}, ("document", n + ".mp4" + (f".{i + 1:03d}" if k > 1 else ""), part)); st["wyslane"] += 1
                        with open(self.p("wyniki", f), "w") as q: json.dump(st, q)
                    self.say(st["chat"], f"Film {n} gotowy" + (f", {k} czesci" if k > 1 else "")); os.remove(mp4); os.remove(self.p("wyniki", f))
                except Exception: time.sleep(30)
    # ---------------- local network, used by the render PC
    def _http(self, h, method):
        try: code, out = self._route(h, method)
        except Exception: code, out = 500, b""
        try:
            big = isinstance(out, str); h.send_response(code); h.send_header("Content-Length", str(os.path.getsize(out) if big else len(out))); h.send_header("Connection", "close"); h.end_headers()
            if not big: h.wfile.write(out)
            else:
                with open(out, "rb") as f:
                    for b in iter(lambda: f.read(1 << 18), b""): h.wfile.write(b)
        except OSError: pass
        h.close_connection = True
    def _route(self, h, method):
        ts, sha = h.headers.get("X-Czas", ""), h.headers.get("X-Sha", ""); size = int(h.headers.get("Content-Length") or 0)
        if not hmac.compare_digest(h.headers.get("X-Podpis", ""), sign(self.key, method, h.path, ts, sha)): return 403, b""
        if not ts.isdigit() or abs(time.time() - int(ts)) > 600: return 408, str(int(time.time())).encode()    # clocks differ: tell the PC our time
        d, _, f = h.path.lstrip("/").partition("/"); n = f.rsplit(".", 1)[0]; done = lambda x: self.p("wyniki", x + ".gotowe")
        # ---- the computer that orders renders
        if method == "GET" and d == "stan":
            st = open(self.p("status.txt"), encoding="utf-8").read().strip() if os.path.exists(self.p("status.txt")) else ""
            return 200, json.dumps({"zlecenia": self._names(), "status": st, "komputer_widziany_s": int(time.time() - self.seen) if self.seen else None, "filmy": [x[:-7] for x in os.listdir(self.p("wyniki")) if x.endswith(".gotowe")]}).encode()
        if method == "PUT" and d == "nowe" and size < 40 << 20:
            b = h.rfile.read(size)
            if hashlib.sha256(b).hexdigest() != sha: return 400, b""
            x = self._accept(b, "siec"); return (200, x.encode()) if x else (400, b"")
        if method == "GET" and d == "film" and NAME.fullmatch(f) and os.path.exists(done(f)): return 200, self.p("wyniki", f + ".mp4")
        if method == "PUT" and d == "odebrane" and NAME.fullmatch(f) and os.path.exists(done(f)): os.remove(done(f)); os.remove(self.p("wyniki", f + ".mp4")); return 200, b"ok"
        self.seen = time.time()
        if method == "GET" and d == "lista":
            r = {}
            for x in self._names():
                with open(self.p("zlecenia", x + ".json"), encoding="utf-8") as q: r[x] = q.read()
            return 200, json.dumps({"zlecenia": r, "pauza": os.path.exists(self.p("PAUZA.txt"))}).encode()
        if method == "GET" and d == "paczka" and NAME.fullmatch(f):
            with open(self.p("zlecenia", f + ".zip"), "rb") as q: return 200, q.read()
        if method == "PUT" and size < 4 << 30 and (h.path in ("/status.txt", "/podglad.png") or d == "wynik" and NAME.fullmatch(n) and f == n + ".mp4"):
            t = self.p(uuid.uuid4().hex + ".part"); g = hashlib.sha256(); left = size
            try:
                with open(t, "wb") as q:
                    while left:
                        b = h.rfile.read(min(1 << 20, left))
                        if not b: return 400, b""
                        q.write(b); g.update(b); left -= len(b)
                if g.hexdigest() != sha: return 400, b""
                if d != "wynik": os.replace(t, self.p(h.path[1:])); return 200, b"ok"
                c = self.p("zlecenia", n + ".chat")
                if not os.path.exists(c): return 200, b"ok"      # cancelled or already received
                with open(c) as q: chat = q.read()
                os.replace(t, self.p("wyniki", f))
                with open(self.p("wyniki", n + ".gotowe"), "w") as q: json.dump({"chat": chat, "wyslane": 0}, q)
                self._drop(n); return 200, b"ok"
            finally:
                if os.path.exists(t): os.remove(t)
        return 404, b""

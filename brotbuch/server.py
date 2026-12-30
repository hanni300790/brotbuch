"""Unser Brotbuch: kleiner Server für Home Assistant.
Port 8099: nur Home Assistant (Ingress). Port 8080: nur mit gültiger Cloudflare-Access-Anmeldung."""
import base64, json, os, re, secrets, signal, sys, threading, time, urllib.request
from datetime import date, datetime, timedelta, timezone
from urllib.parse import parse_qs
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import jwt

DATA = os.environ.get("BROT_DATA", "/data")
INGRESS = os.environ.get("BROT_INGRESS", "172.30.32.2")
STATE = os.path.join(DATA, "brotbuch.json")
RECIPES = os.path.join(DATA, "rezepte.json")
PROPOSALS = os.path.join(DATA, "vorschlaege.json")
PHOTOS = os.path.join(DATA, "vorschlaege")
MAX_PHOTOS, MAX_OPEN, MAX_PROPOSALS = 6, 10, 300
LOCK = threading.Lock()
UPLOAD = threading.Lock()  # große Uploads nacheinander, damit der Speicher reicht
try:
    with open(os.path.join(DATA, "options.json"), encoding="utf8") as f:
        OPT = json.load(f)
except FileNotFoundError:
    OPT = {}
opt = lambda k: str(OPT.get(k) or "").strip()
TEAM = re.sub(r"^https?://|/.*$", "", opt("access_team"))
if TEAM and "." not in TEAM:
    TEAM += ".cloudflareaccess.com"
AUD = opt("access_aud")
OWNER = opt("email_ich").lower()
MAX_USERS = 50
KEYS = jwt.PyJWKClient(f"https://{TEAM}/cdn-cgi/access/certs", cache_keys=True) if TEAM and AUD else None

with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "index.html"), "rb") as f:
    PAGE = f.read()
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "icon.png"), "rb") as f:
    ICON = f.read()


def changes(path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "CHANGELOG.md")):
    """Versionshinweise aus CHANGELOG.md, neueste zuerst."""
    out = []
    with open(path, encoding="utf8") as f:
        for line in f:
            if m := re.match(r"## (\d+\.\d+\.\d+)(?: \((.+)\))?\s*$", line):
                out.append({"v": m[1], "date": m[2] or "", "items": []})
            elif out and line.startswith("- "):
                out[-1]["items"].append(line[2:].strip())
    return out


CHANGES = changes()


def load():
    if not os.path.exists(STATE):  # defekte Datei soll auffallen, nicht überschrieben werden
        return {"u": {}, "sent": ""}
    with open(STATE, encoding="utf8") as f:
        return json.load(f)


def store(s, path=STATE):
    with open(path + ".tmp", "w", encoding="utf8") as f:
        json.dump(s, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.replace(path + ".tmp", path)


def clean_cfg(c):
    """Vorgaben für den Zeitplan."""
    hm = lambda x, e: x if isinstance(x, str) and re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", x) else e
    whole = lambda x, lo, hi, e: x if type(x) is int and lo <= x <= hi else e
    return {"mach": c.get("mach") is True, "m1": whole(c.get("m1"), 5, 6, 6), "m2": whole(c.get("m2"), 1, 2, 2), "cap": whole(c.get("cap"), 1, 4, 1), "sour": c.get("sour") is not False, "sh": whole(c.get("sh"), 1, 48, 24), "night": c.get("night") is True, "from": hm(c.get("from"), "22:00"), "to": hm(c.get("to"), "06:00")}


def clean_run(run):
    """Laufender Plan: Schritte mit Zeitpunkt in Millisekunden seit 1970."""
    if run is None:
        return None
    ms = lambda x: type(x) in (int, float) and 1.5e12 < x < 5e12
    st, sel = run["steps"], run["sel"]
    if not (ms(run["id"]) and isinstance(st, list) and 0 < len(st) <= 200 and isinstance(sel, dict) and len(sel) <= 100
            and all(re.fullmatch(r"[a-z0-9-]{1,40}", k) and v in range(1, 7) for k, v in sel.items())):
        raise ValueError("Plan ungültig")
    out = []
    for x in st:
        w = x.get("w")
        if not (ms(x["t"]) and re.fullmatch(r"[a-z]{1,10}", x["kind"]) and all(isinstance(x[k], str) and len(x[k]) <= 400 for k in ("x", "s", "who"))
                and (w is None or len(w) == 2 and all(ms(y) for y in w))):
            raise ValueError("Schritt ungültig")
        out.append({**{k: x[k] for k in ("kind", "t", "x", "s", "who")}, "d": x.get("d") is True, **({"w": w} if w else {})})
    tm = run.get("tm")
    if tm is not None:
        if not (type(tm["i"]) is int and 0 <= tm["i"] < len(out) and ms(tm["from"]) and ms(tm["to"])):
            raise ValueError("Timer ungültig")
        tm = {k: tm[k] for k in ("i", "from", "to")}
    return {"id": run["id"], "sel": sel, "steps": out, "tm": tm}


def clean_history(h):
    """Gebackene Brote, neueste zuerst: Zeitpunkt, Brote, Sterne, Notiz."""
    if not (isinstance(h, list) and len(h) <= 500):
        raise ValueError("Historie ungültig")
    out = []
    for x in h:
        sel, note = x["sel"], x.get("no") or ""
        if not (type(x["t"]) in (int, float) and 1.5e12 < x["t"] < 5e12 and isinstance(sel, dict) and 0 < len(sel) <= 100
                and all(re.fullmatch(r"[a-z0-9-]{1,40}", k) and v in range(1, 7) for k, v in sel.items())
                and x.get("st", 0) in range(6) and isinstance(note, str) and len(note) <= 500):
            raise ValueError("Eintrag ungültig")
        out.append({"t": x["t"], "sel": sel, "st": x.get("st", 0), "no": note})
    return out


def clean(d):
    num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x <= 1e7
    day = lambda x: x if isinstance(x, str) and re.fullmatch(r"\d{4}-\d\d-\d\d", x) and date.fromisoformat(x) else ""
    s, r, f, t = d["s"], d.get("r") or {}, d.get("f") or [], d.get("t") or {}
    if not (isinstance(s, dict) and len(s) <= 300 and all(0 < len(k) <= 60 and num(v) for k, v in s.items())):
        raise ValueError("Vorrat ungültig")
    wd = r.get("day", 6)
    if wd not in range(7) or not (len(f) <= 1000 and all(isinstance(x, str) and len(x) <= 60 for x in f)):
        raise ValueError("Daten ungültig")
    if not (isinstance(t, dict) and len(t) <= 100 and all(re.fullmatch(r"[a-z0-9-]{1,40}", k) and v in range(1, 7) for k, v in t.items())):
        raise ValueError("Backtag ungültig")
    seen = d.get("n") or ""
    if not (isinstance(seen, str) and re.fullmatch(r"(\d{1,4}\.\d{1,4}\.\d{1,4})?", seen)):
        raise ValueError("Version ungültig")
    return {"s": s, "f": f, "t": t, "n": seen, "c": clean_cfg(d.get("c") or {}), "run": clean_run(d.get("run")), "h": clean_history(d.get("h") or []), "r": {"on": r.get("on") is True, "day": wd, "last": day(r.get("last")), "ref": day(r.get("ref"))}}


def recipes():
    if not os.path.exists(RECIPES):
        return []
    with open(RECIPES, encoding="utf8") as f:
        return json.load(f)


def clean_recipes(rs):
    """Prüft das Rezeptbuch. Texte ohne HTML-Zeichen, weil die Seite sie direkt einsetzt."""
    def need(ok, what):
        if not ok:
            raise ValueError(what)
    txt = lambda x, n=80: isinstance(x, str) and 0 < len(x) <= n and not re.search(r"[<>&\"'`]", x)
    num = lambda x, hi=10000: isinstance(x, (int, float)) and not isinstance(x, bool) and 0 <= x <= hi
    pair = lambda x: isinstance(x, list) and len(x) == 2 and num(x[0]) and num(x[1]) and x[0] <= x[1]
    must, may = {"id", "n", "d", "w", "c", "z", "rest", "fold", "proof", "lid", "open", "hand", "form"}, {"ks", "nut", "steps", "plan"}
    need(isinstance(rs, list) and len(rs) <= 1000, "Liste")
    need(len({r["id"] for r in rs}) == len(rs), "doppelte Kennung")
    for r in rs:
        i = r["id"]
        need(re.fullmatch(r"[a-z0-9-]{1,40}", i) and must <= set(r) <= must | may, f"{i}: Felder")
        need(txt(r["n"]) and txt(r["d"], 200) and txt(r["w"]) and txt(r["hand"]) and txt(r["form"], 400), f"{i}: Text")
        need(len(r["c"]) == 2 and all(re.fullmatch(r"#[0-9a-f]{6}", x) for x in r["c"]), f"{i}: Farben")
        need(0 < len(r["z"]) <= 40 and all(len(z) in (2, 3) and txt(z[0], 60) and num(z[1]) and (len(z) == 2 or txt(z[2])) for z in r["z"]), f"{i}: Zutaten")
        need(all(num(r[k]) for k in ("rest", "proof", "lid")) and pair(r["open"]) and all(pair(x) for x in r["fold"]), f"{i}: Zeiten")
        need("ks" not in r or (len(r["ks"]) == 3 and txt(r["ks"][0]) and txt(r["ks"][1]) and num(r["ks"][2])), f"{i}: Kochstück")
        need(all(txt(x, 600) for x in r.get("steps", [])), f"{i}: Schritte")
        need(all(len(x) == 2 and num(x[0]) and txt(x[1], 200) for x in r.get("plan", [])), f"{i}: Zeitplan")
    return rs


def proposals():
    if not os.path.exists(PROPOSALS):
        return []
    with open(PROPOSALS, encoding="utf8") as f:
        return json.load(f)


def visible(me):
    """Der Besitzer sieht alle Vorschläge, alle anderen nur ihre eigenen."""
    return {"admin": me == "owner", "items": [{"id": x["id"], "von": "dir" if x["von"] == "owner" else x["von"], "t": x["t"], "status": x["status"], "name": x["name"], "note": x["note"], "img": [f"api/proposals/{x['id']}/{i}" for i in range(x["n"])]} for x in reversed(proposals()) if me == "owner" or x["von"] == me]}


def clean_proposal(q):
    """Name, Anmerkung und Fotos. Angenommen wird nur JPEG, das Handy wandelt vorher um."""
    name, note, img = q["name"], q["note"], q["img"]
    if not (isinstance(name, str) and len(name) <= 80 and isinstance(note, str) and len(note) <= 500 and isinstance(img, list) and 0 < len(img) <= MAX_PHOTOS):
        raise ValueError("Angaben")
    out = []
    for x in img:
        if not (isinstance(x, str) and x.startswith("data:image/jpeg;base64,")):
            raise ValueError("Foto")
        b = base64.b64decode(x[23:], validate=True)
        if not b.startswith(b"\xff\xd8\xff") or len(b) > 3_000_000:
            raise ValueError("Foto")
        out.append(b)
    return name.strip(), note.strip(), out


def calendar(wd, at, now):
    """Wöchentlicher Termin in Ortszeit des Handys (ohne Zeitzone), nächster passender Wochentag."""
    d = now.date()
    while d.isoweekday() % 7 != wd or (d == now.date() and at <= now.strftime("%H:%M")):
        d += timedelta(days=1)
    start = datetime.combine(d, datetime.strptime(at, "%H:%M").time())
    t = "%Y%m%dT%H%M%S"
    return "\r\n".join([
        "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Unser Brotbuch//DE", "METHOD:PUBLISH", "BEGIN:VEVENT",
        f"UID:sauerteig-{wd}-{at.replace(':', '')}@brotbuch", f"DTSTAMP:{datetime.now(timezone.utc).strftime(t)}Z",
        f"DTSTART:{start.strftime(t)}", "DURATION:PT15M", "RRULE:FREQ=WEEKLY", "SUMMARY:Sauerteig auffrischen",
        "TRANSP:TRANSPARENT", "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Sauerteig auffrischen", "TRIGGER:PT0S",
        "END:VALARM", "END:VEVENT", "END:VCALENDAR", ""]).encode()


def plan_calendar(run):
    """Alle offenen Schritte des laufenden Plans als einzelne Termine mit Hinweis."""
    esc = lambda x: re.sub(r"([\\;,])", r"\\\1", x).replace("\n", " ")
    utc = lambda ms: datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Unser Brotbuch//DE", "METHOD:PUBLISH"]
    for i, x in enumerate(run["steps"]):
        if x["d"]:
            continue
        note = ". ".join(y for y in (x["who"], x["s"]) if y)
        out += ["BEGIN:VEVENT", f"UID:plan-{int(run['id'])}-{i}@brotbuch", f"DTSTAMP:{utc(time.time() * 1000)}", f"DTSTART:{utc(x['t'])}", "DURATION:PT15M",
                "SUMMARY:" + esc("Brot: " + x["x"]), "DESCRIPTION:" + esc(note), "TRANSP:TRANSPARENT",
                "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:" + esc(x["x"]), "TRIGGER:PT0S", "END:VALARM", "END:VEVENT"]
    lines = []
    for line in out + ["END:VCALENDAR"]:  # höchstens 75 Bytes je Zeile
        part = ""
        for ch in line:
            if len((part + ch).encode()) > 73:
                lines.append(part)
                part = " "
            part += ch
        lines.append(part)
    return ("\r\n".join(lines) + "\r\n").encode()


class Base(BaseHTTPRequestHandler):
    timeout = 30
    editor = False  # darf das gemeinsame Rezeptbuch ändern

    def log_message(self, *a):
        pass

    def send(self, code, body, kind="application/json; charset=utf-8", extra=None):
        if not isinstance(body, bytes):
            body = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        for k, v in {"Content-Type": kind, "Content-Length": len(body), "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "same-origin", "X-Frame-Options": "SAMEORIGIN", **(extra or {})}.items():
            self.send_header(k, str(v))
        self.end_headers()
        self.wfile.write(body)

    def handle_any(self, put):
        try:
            me = self.who()
        except Exception as e:
            print("Zugang abgelehnt:", type(e).__name__)
            me = None
        if me is None:
            return self.send(403, "Kein Zugang.".encode(), "text/plain; charset=utf-8")
        path = "/" + self.path.split("?")[0].strip("/")
        if not put and path in ("/", "/index.html"):
            return self.send(200, PAGE, "text/html; charset=utf-8")
        if not put and path in ("/apple-touch-icon.png", "/apple-touch-icon-precomposed.png", "/favicon.ico"):
            return self.send(200, ICON, "image/png", {"Cache-Control": "private, max-age=86400"})
        if not put and path == "/api/state":
            with LOCK:
                mine = load()["u"].get(me, {"v": 0, "d": None})
            return self.send(200, mine)
        if not put and path == "/api/sauerteig.ics":
            q = parse_qs(self.path.partition("?")[2])
            wd, at = q.get("day", [""])[0], q.get("time", [""])[0]
            if not (re.fullmatch("[0-6]", wd) and re.fullmatch("([01][0-9]|2[0-3]):[0-5][0-9]", at)):
                return self.send(400, {"error": "Ungültig"})
            return self.send(200, calendar(int(wd), at, datetime.now()), "text/calendar; charset=utf-8", {"Content-Disposition": 'inline; filename="sauerteig.ics"'})
        if not put and path == "/api/plan.ics":
            with LOCK:
                run = (load()["u"].get(me, {}).get("d") or {}).get("run")
            if not run:
                return self.send(404, "Es läuft gerade kein Plan.".encode(), "text/plain; charset=utf-8")
            return self.send(200, plan_calendar(run), "text/calendar; charset=utf-8", {"Content-Disposition": 'inline; filename="backplan.ics"'})
        if not put and path == "/api/proposals":
            with LOCK:
                return self.send(200, visible(me))
        if not put and (m := re.fullmatch(r"/api/proposals/([0-9a-f]{16})/([0-5])", path)):
            with LOCK:
                ok = any(x["id"] == m[1] and int(m[2]) < x["n"] and me in ("owner", x["von"]) for x in proposals())
            try:
                if not ok:
                    raise FileNotFoundError
                with open(os.path.join(PHOTOS, f"{m[1]}-{m[2]}.jpg"), "rb") as f:
                    return self.send(200, f.read(), "image/jpeg", {"Cache-Control": "private, max-age=86400"})
            except FileNotFoundError:
                return self.send(404, {"error": "Nicht gefunden"})
        if not put and path == "/api/changes":
            return self.send(200, CHANGES)
        if not put and path == "/api/recipes":
            with LOCK:
                return self.send(200, recipes())
        if not (put and (path == "/api/me" or path == "/api/recipes" and self.editor)):
            return self.send(404, {"error": "Nicht gefunden"})
        if self.headers.get("X-Brotbuch") != "1":
            return self.send(400, {"error": "Ungültig"})
        try:
            n = int(self.headers.get("Content-Length", 0))
            if not 0 < n <= (900_000 if path == "/api/me" else 3_000_000):
                raise ValueError
            q = json.loads(self.rfile.read(n))
            if path == "/api/recipes":
                rs = clean_recipes(q)
            else:
                v, d = q["v"], clean(q["d"])
        except (ValueError, KeyError, TypeError, AttributeError) as e:
            return self.send(400, {"error": "Ungültig", "grund": str(e)[:200]})
        if path == "/api/recipes":
            with LOCK:
                if os.path.exists(RECIPES):
                    store(recipes(), RECIPES + ".vorher")
                store(rs, RECIPES)
            return self.send(200, {"rezepte": len(rs)})
        with LOCK:
            s = load()
            mine = s["u"].get(me, {"v": 0, "d": None})
            if mine["v"] != v:
                return self.send(409, mine)
            if me not in s["u"] and len(s["u"]) >= MAX_USERS:
                return self.send(403, {"error": "Zu viele Personen"})
            s["u"][me] = {"v": v + 1, "d": d}
            store(s)
        self.send(200, {"v": v + 1})

    def do_GET(self):
        self.handle_any(False)

    def do_POST(self):
        """Rezept vorschlagen (alle) oder über einen Vorschlag entscheiden (nur der Besitzer)."""
        self.close_connection = True
        try:
            me = self.who()
        except Exception as e:
            print("Zugang abgelehnt:", type(e).__name__)
            me = None
        if me is None:
            return self.send(403, "Kein Zugang.".encode(), "text/plain; charset=utf-8")
        m = re.fullmatch(r"/api/proposals(?:/([0-9a-f]{16}))?", "/" + self.path.split("?")[0].strip("/"))
        if not m or m[1] and me != "owner":
            return self.send(404, {"error": "Nicht gefunden"})
        try:
            n = int(self.headers.get("Content-Length", 0))
            if self.headers.get("X-Brotbuch") != "1" or not 0 < n <= (1000 if m[1] else 16_000_000):
                raise ValueError("Anfrage")
            if m[1]:
                status = json.loads(self.rfile.read(n))["status"]
                if status not in ("neu", "ja", "nein"):
                    raise ValueError("Status")
                with LOCK:
                    ps = proposals()
                    hit = [x for x in ps if x["id"] == m[1]]
                    if hit:
                        hit[0]["status"] = status
                        store(ps, PROPOSALS)
                    return self.send(200 if hit else 404, visible(me) if hit else {"error": "Nicht gefunden"})
            with UPLOAD:
                name, note, img = clean_proposal(json.loads(self.rfile.read(n)))
                with LOCK:
                    ps = proposals()
                    if len(ps) >= MAX_PROPOSALS or sum(x["von"] == me and x["status"] == "neu" for x in ps) >= MAX_OPEN:
                        return self.send(429, {"error": "Zu viele offene Vorschläge"})
                    i = secrets.token_hex(8)
                    os.makedirs(PHOTOS, exist_ok=True)
                    for k, b in enumerate(img):
                        with open(os.path.join(PHOTOS, f"{i}-{k}.jpg"), "wb") as f:
                            f.write(b)
                    ps.append({"id": i, "von": me, "t": int(time.time() * 1000), "status": "neu", "name": name, "note": note, "n": len(img)})
                    store(ps, PROPOSALS)
                    return self.send(200, visible(me))
        except (ValueError, KeyError, TypeError) as e:
            return self.send(400, {"error": "Ungültig", "grund": str(e)[:200]})

    def do_PUT(self):
        self.handle_any(True)


class Ingress(Base):
    editor = True

    def who(self):
        return "owner" if self.client_address[0] == INGRESS else None


class Access(Base):
    def who(self):
        token = self.headers.get("Cf-Access-Jwt-Assertion")
        if not (KEYS and token):
            return None
        key = KEYS.get_signing_key_from_jwt(token).key
        c = jwt.decode(token, key, algorithms=["RS256"], audience=AUD, issuer=f"https://{TEAM}", options={"require": ["exp", "iss", "aud"]})
        mail = str(c.get("email") or "").strip().lower()
        if "@" not in mail or len(mail) > 254:  # z. B. Dienst-Token ohne Person
            return None
        return "owner" if mail == OWNER else mail


def due_date(r):
    """Erster gewählter Wochentag nach dem letzten Bezugstag (0 = Sonntag wie im Browser)."""
    d = date.fromisoformat(r["ref"]) + timedelta(days=1)
    while d.isoweekday() % 7 != r["day"]:
        d += timedelta(days=1)
    return d


def notify(text):
    service = opt("notify_service").removeprefix("notify.")
    urllib.request.urlopen(urllib.request.Request(
        f"http://supervisor/core/api/services/notify/{service}", method="POST",
        data=json.dumps({"title": "Unser Brotbuch", "message": text}).encode(),
        headers={"Authorization": f"Bearer {os.environ['SUPERVISOR_TOKEN']}", "Content-Type": "application/json"}), timeout=20).close()


def remind_steps(now_ms):
    """Fällige Schritte des laufenden Plans, je Schritt und Zeitpunkt einmal."""
    if not (opt("notify_service") and os.environ.get("SUPERVISOR_TOKEN")):
        return
    with LOCK:
        s = load()
    run = (s["u"].get("owner", {}).get("d") or {}).get("run")
    for i, x in enumerate(run["steps"] if run else []):
        key = f"{int(run['id'])}-{i}-{int(x['t'])}"
        if x["d"] or not x["t"] <= now_ms < x["t"] + 30 * 60000 or key in s.get("psent", []):
            continue
        notify(x["x"] + (f" ({x['who']})" if x["who"] else ""))
        with LOCK:
            s = load()
            s["psent"] = (s.get("psent", []) + [key])[-300:]
            store(s)


def remind(now):
    service, token = opt("notify_service").removeprefix("notify."), os.environ.get("SUPERVISOR_TOKEN")
    if not (service and token and now.strftime("%H:%M") >= (opt("notify_time") or "10:00")):
        return
    with LOCK:
        s = load()
    r = (s["u"].get("owner", {}).get("d") or {}).get("r") or {}
    if not (r.get("on") and r.get("ref")):
        return
    d = due_date(r)
    if d > now.date() or s["sent"] == d.isoformat():
        return
    notify("Zeit, den Sauerteig aufzufrischen.")
    with LOCK:
        s = load()
        s["sent"] = d.isoformat()
        store(s)


def loop():
    while True:
        try:
            remind(datetime.now())
        except Exception as e:
            print("Erinnerung fehlgeschlagen:", e)
        try:
            remind_steps(time.time() * 1000)
        except Exception as e:
            print("Hinweis zum Backplan fehlgeschlagen:", e)
        time.sleep(10)  # kurz, damit der Hinweis zum Backtimer pünktlich kommt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))  # sauber beenden, wenn Home Assistant die App stoppt
    threading.Thread(target=loop, daemon=True).start()
    ext = ThreadingHTTPServer(("0.0.0.0", 8080), Access)
    threading.Thread(target=ext.serve_forever, daemon=True).start()
    print("Brotbuch läuft. Zugang von außen:", "eingerichtet" if KEYS else "gesperrt (noch nicht eingerichtet)")
    ThreadingHTTPServer(("0.0.0.0", 8099), Ingress).serve_forever()

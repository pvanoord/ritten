"""Ritten - eenvoudige, zelf gehoste kilometerregistratie volgens de eisen van de Belastingdienst.

Per auto: merk, type, kenteken en periode van terbeschikkingstelling.
Per rit: datum, begin- en eindstand, vertrek- en aankomstadres, soort rit (zakelijk/woon-werk/prive),
afwijkende route en prive-omrijkilometers.
"""
import json
import os
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from functools import wraps
from io import BytesIO

from flask import (Flask, abort, flash, g, redirect, render_template, request,
                   send_file, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

from export import build_workbook

DATA_DIR = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(__file__), "data"))
DB_PATH = os.path.join(DATA_DIR, "ritten.db")
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")) as _f:
    VERSION = _f.read().strip()
KINDS = {"zakelijk": "Zakelijk", "woonwerk": "Woon-werk", "prive": "Privé"}

os.makedirs(DATA_DIR, exist_ok=True)


def _secret_key():
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    path = os.path.join(DATA_DIR, "secret.key")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    with open(path) as f:
        return f.read().strip()


app = Flask(__name__)
app.config.update(
    SECRET_KEY=_secret_key(),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("SECURE_COOKIES", "0") == "1",
    PERMANENT_SESSION_LIFETIME=timedelta(days=90),
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    home_address TEXT
);
CREATE TABLE IF NOT EXISTS vehicles (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    kenteken TEXT NOT NULL,
    merk TEXT NOT NULL,
    type TEXT NOT NULL,
    start_date TEXT NOT NULL,
    end_date TEXT,
    start_km INTEGER,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS trips (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id),
    date TEXT NOT NULL,
    start_km INTEGER NOT NULL,
    end_km INTEGER NOT NULL,
    from_addr TEXT NOT NULL,
    to_addr TEXT NOT NULL,
    kind TEXT NOT NULL,
    route TEXT,
    detour_km INTEGER NOT NULL DEFAULT 0,
    note TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS vehicle_drivers (
    vehicle_id INTEGER NOT NULL REFERENCES vehicles(id) ON DELETE CASCADE,
    user_id INTEGER NOT NULL REFERENCES users(id),
    added_at TEXT NOT NULL,
    PRIMARY KEY (vehicle_id, user_id)
);
CREATE INDEX IF NOT EXISTS idx_trips_vehicle ON trips(vehicle_id, date, start_km);
CREATE TABLE IF NOT EXISTS addresses (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id),
    label TEXT NOT NULL,
    address TEXT NOT NULL,
    UNIQUE (user_id, label)
);
CREATE TABLE IF NOT EXISTS trip_history (
    id INTEGER PRIMARY KEY,
    trip_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    changed_at TEXT NOT NULL,
    changed_by INTEGER NOT NULL,
    old_data TEXT,
    new_data TEXT
);
"""


# ---------------------------------------------------------------- database

def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.commit()
    conn.close()


init_db()


def now():
    return datetime.now().isoformat(timespec="seconds")


def parse_date(value, field):
    try:
        return date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise ValueError(f"Ongeldige datum bij '{field}'.")


def parse_int(value, field, minimum=0):
    try:
        n = int(str(value).replace(".", "").strip())
    except (TypeError, ValueError):
        raise ValueError(f"'{field}' moet een heel getal zijn.")
    if n < minimum:
        raise ValueError(f"'{field}' mag niet kleiner zijn dan {minimum}.")
    return n


# ---------------------------------------------------------------- auth + csrf

def current_user():
    uid = session.get("uid")
    if not uid:
        return None
    if "user" not in g:
        g.user = db().execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
    return g.user


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user():
            return redirect(url_for("login", next=request.path))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not current_user()["is_admin"]:
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


@app.before_request
def check_csrf():
    if request.method == "POST":
        sent, expected = request.form.get("csrf"), session.get("csrf")
        if not sent or not expected or not secrets.compare_digest(sent, expected):
            abort(400, "Formulier verlopen, probeer opnieuw.")


@app.context_processor
def inject():
    return {"csrf_token": csrf_token, "user": current_user(), "KINDS": KINDS, "VERSION": VERSION}


@app.template_filter("nl_date")
def nl_date(value):
    if not value:
        return ""
    return date.fromisoformat(value).strftime("%d-%m-%Y")


@app.template_filter("km")
def km_filter(value):
    return f"{int(value or 0):,}".replace(",", ".")


@app.route("/setup", methods=["GET", "POST"])
def setup():
    if db().execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        return redirect(url_for("login"))
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        name = request.form.get("name", "").strip()
        password = request.form.get("password", "")
        if not username or not name or len(password) < 8:
            flash("Vul alles in; wachtwoord minimaal 8 tekens.", "error")
        else:
            db().execute("INSERT INTO users (username, name, password_hash, is_admin) VALUES (?,?,?,1)",
                         (username, name, generate_password_hash(password)))
            db().commit()
            flash("Beheerder aangemaakt. Log nu in.", "ok")
            return redirect(url_for("login"))
    return render_template("setup.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if not db().execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        return redirect(url_for("setup"))
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        row = db().execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()
        if row and check_password_hash(row["password_hash"], request.form.get("password", "")):
            session.clear()
            session.permanent = True
            session["uid"] = row["id"]
            nxt = request.args.get("next", "")
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("index"))
        flash("Onjuiste gebruikersnaam of wachtwoord.", "error")
    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/account", methods=["GET", "POST"])
@login_required
def account():
    u = current_user()
    if request.method == "POST":
        home = request.form.get("home_address", "").strip()
        db().execute("UPDATE users SET home_address=? WHERE id=?", (home, u["id"]))
        new = request.form.get("new_password", "")
        if new:
            if not check_password_hash(u["password_hash"], request.form.get("old_password", "")):
                flash("Huidig wachtwoord klopt niet.", "error")
                return redirect(url_for("account"))
            if len(new) < 8:
                flash("Nieuw wachtwoord moet minimaal 8 tekens zijn.", "error")
                return redirect(url_for("account"))
            db().execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(new), u["id"]))
        db().commit()
        flash("Opgeslagen.", "ok")
        return redirect(url_for("account"))
    return render_template("account.html")


# ---------------------------------------------------------------- vehicles

# Een auto heeft een hoofdgebruiker (vehicles.user_id: aan wie de auto ter beschikking staat)
# en eventueel extra bestuurders (vehicle_drivers) die er ook ritten mee rijden.

VEHICLE_COLS = ("v.*, o.name AS owner_name, CASE WHEN v.user_id=:uid THEN 1 ELSE 0 END AS is_owner")
ACCESS = "(v.user_id=:uid OR EXISTS (SELECT 1 FROM vehicle_drivers d WHERE d.vehicle_id=v.id AND d.user_id=:uid))"


def user_vehicles(uid):
    """Auto's waarvan de gebruiker hoofdgebruiker of extra bestuurder is."""
    return db().execute(f"SELECT {VEHICLE_COLS} FROM vehicles v JOIN users o ON o.id=v.user_id "
                        f"WHERE {ACCESS} ORDER BY is_owner DESC, v.start_date DESC", {"uid": uid}).fetchall()


def owned_vehicles(uid):
    return db().execute("SELECT * FROM vehicles WHERE user_id=? ORDER BY start_date DESC", (uid,)).fetchall()


def get_vehicle(vid, uid):
    """Auto waarmee de gebruiker mag rijden (hoofdgebruiker of bestuurder)."""
    v = db().execute(f"SELECT {VEHICLE_COLS} FROM vehicles v JOIN users o ON o.id=v.user_id "
                     f"WHERE v.id=:vid AND {ACCESS}", {"uid": uid, "vid": vid}).fetchone()
    if not v:
        abort(404)
    return v


def get_vehicle_manage(vid):
    """Auto die de huidige gebruiker mag beheren (hoofdgebruiker of beheerder)."""
    u = current_user()
    v = db().execute("SELECT * FROM vehicles WHERE id=?", (vid,)).fetchone()
    if not v or not (v["user_id"] == u["id"] or u["is_admin"]):
        abort(404)
    return v


def vehicle_drivers(vid):
    return db().execute("SELECT u.id, u.name, u.username FROM vehicle_drivers d JOIN users u ON u.id=d.user_id "
                        "WHERE d.vehicle_id=? ORDER BY u.name", (vid,)).fetchall()


def active_vehicles(uid, on_date):
    return db().execute(
        f"SELECT {VEHICLE_COLS} FROM vehicles v JOIN users o ON o.id=v.user_id WHERE {ACCESS} "
        "AND v.start_date<=:d AND (v.end_date IS NULL OR v.end_date>=:d) ORDER BY is_owner DESC, v.start_date DESC",
        {"uid": uid, "d": on_date}).fetchall()


# Ritten die een gebruiker mag zien/bewerken: eigen ritten + alle ritten op auto's waarvan hij hoofdgebruiker is.
TRIP_ACCESS = "(t.user_id=:uid OR t.vehicle_id IN (SELECT id FROM vehicles WHERE user_id=:uid))"


def get_trip(tid, uid):
    t = db().execute(f"SELECT t.* FROM trips t WHERE t.id=:tid AND {TRIP_ACCESS}", {"tid": tid, "uid": uid}).fetchone()
    if not t:
        abort(404)
    return t


@app.route("/autos")
@login_required
def vehicles():
    return render_template("vehicles.html", vehicles=user_vehicles(current_user()["id"]),
                           today=date.today().isoformat())


@app.route("/autos/nieuw", methods=["GET", "POST"])
@app.route("/autos/<int:vid>", methods=["GET", "POST"])
@login_required
def vehicle_form(vid=None):
    me = current_user()
    v = get_vehicle_manage(vid) if vid else None
    uid = v["user_id"] if v else me["id"]
    all_users = db().execute("SELECT id, name, username FROM users WHERE active=1 ORDER BY name").fetchall()

    def form(values):
        drivers = vehicle_drivers(vid) if vid else []
        linked = {d["id"] for d in drivers} | {uid}
        return render_template("vehicle_form.html", v=values, vid=vid, drivers=drivers,
                               candidates=[u for u in all_users if u["id"] not in linked],
                               all_users=all_users, owner_id=uid,
                               has_open=any(x["end_date"] is None for x in owned_vehicles(uid)))

    if request.method == "POST":
        f = request.form
        if me["is_admin"] and f.get("owner_id"):
            uid = parse_int(f.get("owner_id"), "Hoofdgebruiker")
            if not any(u["id"] == uid for u in all_users):
                abort(400)
        try:
            kenteken = f.get("kenteken", "").strip().upper().replace(" ", "")
            merk = f.get("merk", "").strip()
            typ = f.get("type", "").strip()
            if not (kenteken and merk and typ):
                raise ValueError("Kenteken, merk en type zijn verplicht.")
            start = parse_date(f.get("start_date"), "In gebruik vanaf")
            end = parse_date(f.get("end_date"), "In gebruik tot") if f.get("end_date") else None
            if end and end < start:
                raise ValueError("Einddatum ligt voor de begindatum.")
            start_km = parse_int(f.get("start_km"), "Kilometerstand bij start") if f.get("start_km") else None
        except ValueError as e:
            flash(str(e), "error")
            return form(f)
        if v:
            outside = db().execute(
                "SELECT COUNT(*) FROM trips WHERE vehicle_id=? AND (date<? OR (? IS NOT NULL AND date>?))",
                (vid, start, end, end)).fetchone()[0]
            if outside:
                flash(f"Er zijn {outside} ritten buiten deze periode. Pas eerst die ritten aan.", "error")
                return form(f)
            db().execute("UPDATE vehicles SET user_id=?, kenteken=?, merk=?, type=?, start_date=?, end_date=?, "
                         "start_km=? WHERE id=?", (uid, kenteken, merk, typ, start, end, start_km, vid))
            db().execute("DELETE FROM vehicle_drivers WHERE vehicle_id=? AND user_id=?", (vid, uid))
        else:
            if f.get("close_previous"):
                prev_end = (date.fromisoformat(start) - timedelta(days=1)).isoformat()
                for old in db().execute("SELECT * FROM vehicles WHERE user_id=? AND end_date IS NULL "
                                        "AND start_date<?", (uid, start)).fetchall():
                    db().execute("UPDATE vehicles SET end_date=? WHERE id=?", (prev_end, old["id"]))
                    flash(f"{old['kenteken']} afgesloten per {nl_date(prev_end)}.", "ok")
            db().execute("INSERT INTO vehicles (user_id, kenteken, merk, type, start_date, end_date, start_km, "
                         "created_at) VALUES (?,?,?,?,?,?,?,?)",
                         (uid, kenteken, merk, typ, start, end, start_km, now()))
        db().commit()
        flash("Auto opgeslagen.", "ok")
        if not v:
            new_id = db().execute("SELECT MAX(id) FROM vehicles WHERE user_id=?", (uid,)).fetchone()[0]
            return redirect(url_for("vehicle_form", vid=new_id))
        return redirect(url_for("vehicles"))
    return form(v or {"start_date": date.today().isoformat()})


@app.route("/autos/<int:vid>/bestuurder", methods=["POST"])
@login_required
def vehicle_driver(vid):
    v = get_vehicle_manage(vid)
    user_id = request.form.get("user_id", type=int)
    target = db().execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    if not target:
        abort(400)
    if request.form.get("action") == "remove":
        db().execute("DELETE FROM vehicle_drivers WHERE vehicle_id=? AND user_id=?", (vid, user_id))
        flash(f"{target['name']} is geen bestuurder meer van {v['kenteken']}. Eerdere ritten blijven bewaard.", "ok")
    elif user_id != v["user_id"]:
        db().execute("INSERT OR IGNORE INTO vehicle_drivers (vehicle_id, user_id, added_at) VALUES (?,?,?)",
                     (vid, user_id, now()))
        flash(f"{target['name']} kan nu ritten registreren met {v['kenteken']}.", "ok")
    db().commit()
    return redirect(url_for("vehicle_form", vid=vid))


# ---------------------------------------------------------------- trips

def trip_dict(row):
    return {k: row[k] for k in row.keys()} if row else None


def log_history(trip_id, action, old=None, new=None):
    db().execute("INSERT INTO trip_history (trip_id, action, changed_at, changed_by, old_data, new_data) "
                 "VALUES (?,?,?,?,?,?)",
                 (trip_id, action, now(), current_user()["id"],
                  json.dumps(old, ensure_ascii=False) if old else None,
                  json.dumps(new, ensure_ascii=False) if new else None))


def last_trip(vehicle_id, exclude_id=None):
    return db().execute(
        "SELECT * FROM trips WHERE vehicle_id=? AND id IS NOT ? ORDER BY date DESC, end_km DESC LIMIT 1",
        (vehicle_id, exclude_id)).fetchone()


def neighbours(vehicle_id, d, start_km, exclude_id=None):
    """Vorige en volgende rit op dezelfde auto, op volgorde van kilometerstand."""
    prev = db().execute(
        "SELECT * FROM trips WHERE vehicle_id=? AND id IS NOT ? AND (date<? OR (date=? AND start_km<?)) "
        "ORDER BY date DESC, start_km DESC LIMIT 1", (vehicle_id, exclude_id, d, d, start_km)).fetchone()
    nxt = db().execute(
        "SELECT * FROM trips WHERE vehicle_id=? AND id IS NOT ? AND (date>? OR (date=? AND start_km>?)) "
        "ORDER BY date, start_km LIMIT 1", (vehicle_id, exclude_id, d, d, start_km)).fetchone()
    return prev, nxt


def saved_addresses(uid):
    """Vaste adressen van de gebruiker; het thuisadres uit Account staat er altijd bij."""
    rows = [dict(r) for r in db().execute(
        "SELECT * FROM addresses WHERE user_id=? ORDER BY label COLLATE NOCASE", (uid,)).fetchall()]
    home = current_user()["home_address"]
    if home and not any(r["address"] == home for r in rows):
        rows.insert(0, {"id": None, "label": "Thuis", "address": home})
    return rows


def known_addresses(uid):
    """Suggesties: vaste adressen eerst, daarna vaakst gebruikte adressen uit ritten."""
    saved = [r["address"] for r in saved_addresses(uid)]
    rows = db().execute(
        "SELECT addr, COUNT(*) c FROM (SELECT from_addr addr FROM trips WHERE user_id=? "
        "UNION ALL SELECT to_addr FROM trips WHERE user_id=?) GROUP BY addr ORDER BY c DESC LIMIT 100",
        (uid, uid)).fetchall()
    return saved + [r["addr"] for r in rows if r["addr"] not in saved]


def save_address(uid, label, address):
    """Sla adres op onder een naam; bestaande naam wordt overschreven."""
    label, address = label.strip()[:60], address.strip()
    if not label or not address:
        raise ValueError("Naam en adres zijn verplicht.")
    db().execute("INSERT INTO addresses (user_id, label, address) VALUES (?,?,?) "
                 "ON CONFLICT(user_id, label) DO UPDATE SET address=excluded.address", (uid, label, address))


@app.route("/adressen", methods=["GET", "POST"])
@login_required
def addresses():
    uid = current_user()["id"]
    if request.method == "POST":
        action = request.form.get("action")
        aid = request.form.get("id", type=int)
        try:
            if action == "delete":
                db().execute("DELETE FROM addresses WHERE id=? AND user_id=?", (aid, uid))
                flash("Adres verwijderd.", "ok")
            elif action == "update":
                label = request.form.get("label", "").strip()
                address = request.form.get("address", "").strip()
                if not label or not address:
                    raise ValueError("Naam en adres zijn verplicht.")
                db().execute("UPDATE addresses SET label=?, address=? WHERE id=? AND user_id=?",
                             (label[:60], address, aid, uid))
                flash("Adres bijgewerkt.", "ok")
            else:
                save_address(uid, request.form.get("label", ""), request.form.get("address", ""))
                flash("Adres opgeslagen.", "ok")
            db().commit()
        except ValueError as e:
            flash(str(e), "error")
        except sqlite3.IntegrityError:
            flash("Je hebt al een adres met die naam.", "error")
        return redirect(url_for("addresses"))
    return render_template("addresses.html", saved=saved_addresses(uid),
                           prefill=request.args.get("adres", ""))


def validate_trip(f, uid, trip_id=None):
    vehicle = get_vehicle(parse_int(f.get("vehicle_id"), "Auto"), uid)
    d = parse_date(f.get("date"), "Datum")
    if d < vehicle["start_date"] or (vehicle["end_date"] and d > vehicle["end_date"]):
        raise ValueError(f"{vehicle['kenteken']} was op {nl_date(d)} niet in gebruik "
                         f"({nl_date(vehicle['start_date'])} t/m {nl_date(vehicle['end_date']) or 'heden'}).")
    start_km = parse_int(f.get("start_km"), "Beginstand")
    end_km = parse_int(f.get("end_km"), "Eindstand")
    if end_km <= start_km:
        raise ValueError("Eindstand moet hoger zijn dan beginstand.")
    from_addr = f.get("from_addr", "").strip()
    to_addr = f.get("to_addr", "").strip()
    if not from_addr or not to_addr:
        raise ValueError("Vertrek- en aankomstadres zijn verplicht.")
    if " ".join(from_addr.split()).casefold() == " ".join(to_addr.split()).casefold():
        raise ValueError("Vertrek- en aankomstadres mogen niet hetzelfde zijn.")
    kind = f.get("kind")
    if kind not in KINDS:
        raise ValueError("Kies het soort rit.")
    detour = parse_int(f.get("detour_km") or 0, "Privé-omrijkilometers")
    if kind == "prive":
        detour = 0
    if detour > end_km - start_km:
        raise ValueError("Omrijkilometers kunnen niet meer zijn dan de ritafstand.")
    prev, nxt = neighbours(vehicle["id"], d, start_km, trip_id)
    if prev and start_km < prev["end_km"]:
        raise ValueError(f"Beginstand overlapt met de rit van {nl_date(prev['date'])} "
                         f"(eindstand {km_filter(prev['end_km'])}).")
    if nxt and end_km > nxt["start_km"]:
        raise ValueError(f"Eindstand overlapt met de rit van {nl_date(nxt['date'])} "
                         f"(beginstand {km_filter(nxt['start_km'])}).")
    warnings = []
    if prev and start_km > prev["end_km"]:
        warnings.append(f"Let op: {km_filter(start_km - prev['end_km'])} km niet geregistreerd sinds de rit van "
                        f"{nl_date(prev['date'])}.")
    if nxt and end_km < nxt["start_km"]:
        warnings.append(f"Let op: {km_filter(nxt['start_km'] - end_km)} km niet geregistreerd tot de rit van "
                        f"{nl_date(nxt['date'])}.")
    data = dict(vehicle_id=vehicle["id"], date=d, start_km=start_km, end_km=end_km, from_addr=from_addr,
                to_addr=to_addr, kind=kind, route=f.get("route", "").strip() or None, detour_km=detour,
                note=f.get("note", "").strip() or None)
    return data, warnings


@app.route("/")
@login_required
def index():
    uid = current_user()["id"]
    year = request.args.get("jaar", str(date.today().year))
    if not year.isdigit():
        year = str(date.today().year)
    trips = db().execute(
        "SELECT t.*, v.kenteken, d.name AS driver_name FROM trips t JOIN vehicles v ON v.id=t.vehicle_id "
        f"JOIN users d ON d.id=t.user_id WHERE {TRIP_ACCESS} AND substr(t.date,1,4)=:y "
        "ORDER BY t.date DESC, t.start_km DESC", {"uid": uid, "y": year}).fetchall()
    totals = {k: 0 for k in KINDS}
    detour = 0
    for t in trips:
        totals[t["kind"]] += t["end_km"] - t["start_km"]
        detour += t["detour_km"]
    private_total = totals["prive"] + detour
    years = [r[0] for r in db().execute(
        f"SELECT DISTINCT substr(t.date,1,4) FROM trips t WHERE {TRIP_ACCESS} ORDER BY 1 DESC", {"uid": uid})]
    if str(date.today().year) not in years:
        years.insert(0, str(date.today().year))
    has_vehicle = bool(user_vehicles(uid))
    return render_template("index.html", trips=trips, totals=totals, detour=detour,
                           private_total=private_total, year=year, years=years, has_vehicle=has_vehicle)


@app.route("/rit/nieuw", methods=["GET", "POST"])
@app.route("/rit/<int:tid>", methods=["GET", "POST"])
@login_required
def trip_form(tid=None):
    uid = current_user()["id"]
    trip = None
    if tid:
        trip = get_trip(tid, uid)
    vehicles_all = user_vehicles(uid)
    if not vehicles_all:
        flash("Je hebt nog geen auto. Voeg er een toe, of vraag de hoofdgebruiker je als bestuurder te koppelen.",
              "error")
        return redirect(url_for("vehicle_form"))
    driver = None
    if trip and trip["user_id"] != uid:
        driver = db().execute("SELECT name FROM users WHERE id=?", (trip["user_id"],)).fetchone()["name"]

    if request.method == "POST":
        try:
            data, warnings = validate_trip(request.form, uid, tid)
        except ValueError as e:
            flash(str(e), "error")
            return render_template("trip_form.html", t=request.form, tid=tid, vehicles=vehicles_all,
                                   addresses=known_addresses(uid), saved=saved_addresses(uid), driver=driver)
        if trip:
            old = trip_dict(trip)
            db().execute("UPDATE trips SET vehicle_id=:vehicle_id, date=:date, start_km=:start_km, end_km=:end_km, "
                         "from_addr=:from_addr, to_addr=:to_addr, kind=:kind, route=:route, detour_km=:detour_km, "
                         "note=:note, updated_at=:ts WHERE id=:id", {**data, "ts": now(), "id": tid})
            log_history(tid, "gewijzigd", old, data)
        else:
            ts = now()
            cur = db().execute(
                "INSERT INTO trips (user_id, vehicle_id, date, start_km, end_km, from_addr, to_addr, kind, route, "
                "detour_km, note, created_at, updated_at) VALUES (:uid, :vehicle_id, :date, :start_km, :end_km, "
                ":from_addr, :to_addr, :kind, :route, :detour_km, :note, :ts, :ts)", {**data, "uid": uid, "ts": ts})
            log_history(cur.lastrowid, "aangemaakt", None, data)
        saved = {(r["label"], r["address"]) for r in saved_addresses(uid)}
        for field in ("from", "to"):
            label = request.form.get(f"save_{field}_label", "").strip()
            if label and (label, data[f"{field}_addr"]) not in saved:
                save_address(uid, label, data[f"{field}_addr"])
                flash(f"Adres opgeslagen als '{label}'.", "ok")
        db().commit()
        for w in warnings:
            flash(w, "warn")
        flash(f"Rit opgeslagen ({km_filter(data['end_km'] - data['start_km'])} km).", "ok")
        return redirect(url_for("index", jaar=data["date"][:4]))

    if trip:
        t = trip_dict(trip)
    else:
        today = date.today().isoformat()
        active = active_vehicles(uid, today)
        vehicle = active[0] if active else vehicles_all[0]
        t = {"date": today, "vehicle_id": vehicle["id"], "kind": "zakelijk"}
        prev = last_trip(vehicle["id"])
        if prev:
            t["start_km"] = prev["end_km"]
            t["from_addr"] = prev["to_addr"]
        else:
            t["start_km"] = vehicle["start_km"] or ""
            t["from_addr"] = current_user()["home_address"] or ""
        # retourrit
        ret = request.args.get("retour", type=int)
        if ret:
            src = db().execute("SELECT * FROM trips WHERE id=? AND user_id=?", (ret, uid)).fetchone()
            if src and any(v["id"] == src["vehicle_id"] for v in vehicles_all):
                t.update(vehicle_id=src["vehicle_id"], kind=src["kind"], from_addr=src["to_addr"],
                         to_addr=src["from_addr"], note=src["note"])
                p = last_trip(src["vehicle_id"])
                t["start_km"] = p["end_km"] if p else src["end_km"]
                if src["date"] >= today:
                    t["date"] = src["date"]
                t["end_km"] = t["start_km"] + (src["end_km"] - src["start_km"])
    history = []
    if tid:
        history = db().execute("SELECT h.*, u.name FROM trip_history h JOIN users u ON u.id=h.changed_by "
                               "WHERE trip_id=? ORDER BY h.id", (tid,)).fetchall()
    last_km = {v["id"]: (last_trip(v["id"])["end_km"] if last_trip(v["id"]) else (v["start_km"] or ""))
               for v in vehicles_all}
    return render_template("trip_form.html", t=t, tid=tid, vehicles=vehicles_all,
                           addresses=known_addresses(uid), saved=saved_addresses(uid), history=history,
                           last_km=last_km, driver=driver)


@app.route("/rit/<int:tid>/verwijderen", methods=["POST"])
@login_required
def trip_delete(tid):
    trip = get_trip(tid, current_user()["id"])
    log_history(tid, "verwijderd", trip_dict(trip), None)
    db().execute("DELETE FROM trips WHERE id=?", (tid,))
    db().commit()
    flash("Rit verwijderd (vastgelegd in de wijzigingshistorie).", "ok")
    return redirect(url_for("index", jaar=trip["date"][:4]))


# ---------------------------------------------------------------- export

@app.route("/export")
@login_required
def export():
    u = current_user()
    year = request.args.get("jaar", type=int) or date.today().year
    target = u
    if request.args.get("gebruiker", type=int) and u["is_admin"]:
        target = db().execute("SELECT * FROM users WHERE id=?", (request.args.get("gebruiker", type=int),)).fetchone()
        if not target:
            abort(404)
    y0, y1 = f"{year}-01-01", f"{year}-12-31"
    p = {"uid": target["id"], "y0": y0, "y1": y1}
    # Auto's als hoofdgebruiker (alle ritten, ook van andere bestuurders) en als extra bestuurder (eigen ritten).
    vehicles = db().execute(
        f"SELECT {VEHICLE_COLS} FROM vehicles v JOIN users o ON o.id=v.user_id WHERE {ACCESS} "
        "AND v.start_date<=:y1 AND (v.end_date IS NULL OR v.end_date>=:y0) "
        "ORDER BY is_owner DESC, v.start_date", p).fetchall()
    vehicles = [dict(v, drivers=", ".join(d["name"] for d in vehicle_drivers(v["id"]))) for v in vehicles]
    trips = db().execute(
        "SELECT t.*, d.name AS driver_name FROM trips t JOIN users d ON d.id=t.user_id "
        f"WHERE {TRIP_ACCESS} AND t.date BETWEEN :y0 AND :y1 ORDER BY t.date, t.start_km", p).fetchall()
    history = db().execute(
        "SELECT h.*, u.name FROM trip_history h JOIN users u ON u.id=h.changed_by "
        f"WHERE (h.action != 'aangemaakt' AND h.trip_id IN (SELECT t.id FROM trips t WHERE {TRIP_ACCESS})) "
        "OR (h.action='verwijderd' AND (json_extract(h.old_data,'$.user_id')=:uid OR "
        "json_extract(h.old_data,'$.vehicle_id') IN (SELECT id FROM vehicles WHERE user_id=:uid))) "
        "ORDER BY h.id", p).fetchall()
    history = [h for h in history
               if y0 <= (json.loads(h["old_data"] or h["new_data"] or "{}").get("date") or "") <= y1]
    wb = build_workbook(target, year, vehicles, trips, history, KINDS)
    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    name = f"rittenregistratie_{year}_{target['username']}.xlsx"
    return send_file(buf, as_attachment=True, download_name=name,
                     mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")


# ---------------------------------------------------------------- admin

@app.route("/beheer", methods=["GET", "POST"])
@admin_required
def admin():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "create":
            username = request.form.get("username", "").strip().lower()
            name = request.form.get("name", "").strip()
            password = request.form.get("password", "")
            if not username or not name or len(password) < 8:
                flash("Vul alles in; wachtwoord minimaal 8 tekens.", "error")
            elif db().execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                flash("Die gebruikersnaam bestaat al.", "error")
            else:
                db().execute("INSERT INTO users (username, name, password_hash, is_admin) VALUES (?,?,?,?)",
                             (username, name, generate_password_hash(password),
                              1 if request.form.get("is_admin") else 0))
                flash(f"Gebruiker {username} aangemaakt.", "ok")
        else:
            uid = request.form.get("uid", type=int)
            if uid == current_user()["id"] and action in ("toggle", "toggle_admin"):
                flash("Je kunt jezelf niet uitschakelen of je beheerrechten afnemen.", "error")
            elif action == "reset":
                pw = request.form.get("password", "")
                if len(pw) < 8:
                    flash("Wachtwoord minimaal 8 tekens.", "error")
                else:
                    db().execute("UPDATE users SET password_hash=? WHERE id=?", (generate_password_hash(pw), uid))
                    flash("Wachtwoord gewijzigd.", "ok")
            elif action == "toggle":
                db().execute("UPDATE users SET active=1-active WHERE id=?", (uid,))
            elif action == "toggle_admin":
                db().execute("UPDATE users SET is_admin=1-is_admin WHERE id=?", (uid,))
        db().commit()
        return redirect(url_for("admin"))
    users = db().execute(
        "SELECT u.*, (SELECT COUNT(*) FROM trips t WHERE t.user_id=u.id) n FROM users u ORDER BY u.name").fetchall()
    all_vehicles = db().execute(
        "SELECT v.*, o.name AS owner_name, (SELECT group_concat(u.name, ', ') FROM vehicle_drivers d "
        "JOIN users u ON u.id=d.user_id WHERE d.vehicle_id=v.id) AS drivers "
        "FROM vehicles v JOIN users o ON o.id=v.user_id ORDER BY v.end_date IS NOT NULL, v.kenteken").fetchall()
    return render_template("admin.html", users=users, year=date.today().year, vehicles=all_vehicles)


@app.route("/manifest.webmanifest")
def manifest():
    return app.send_static_file("manifest.webmanifest"), 200, {"Content-Type": "application/manifest+json"}


@app.errorhandler(403)
def forbidden(_e):
    return render_template("error.html", msg="Geen toegang."), 403


@app.errorhandler(404)
def not_found(_e):
    return render_template("error.html", msg="Niet gevonden."), 404


@app.errorhandler(400)
def bad_request(e):
    return render_template("error.html", msg=e.description), 400


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=8000, debug=True)

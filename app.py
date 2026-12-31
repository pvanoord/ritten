"""Ritten - eenvoudige, zelf gehoste kilometerregistratie volgens de eisen van de Belastingdienst.

Per auto: merk, type, kenteken en periode van terbeschikkingstelling.
Per rit: datum, begin- en eindstand, vertrek- en aankomstadres, soort rit (zakelijk/woon-werk/prive),
afwijkende route en prive-omrijkilometers.
"""
import base64
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import smtplib
import sqlite3
import ssl
import time
import unicodedata
from datetime import date, datetime, timedelta
from email.message import EmailMessage
from functools import wraps
from io import BytesIO

from cryptography.fernet import Fernet, InvalidToken
import pyotp
import qrcode
from qrcode.image.svg import SvgPathImage
from flask import (Flask, abort, flash, g, make_response, redirect, render_template, request,
                   send_file, session, url_for)
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.security import check_password_hash, generate_password_hash

from export import build_workbook

DATA_DIR = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(__file__), "data"))
DB_PATH = os.path.join(DATA_DIR, "ritten.db")
with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "VERSION")) as _f:
    VERSION = _f.read().strip()
PER_PAGE_DEFAULT, PER_PAGE_MIN, PER_PAGE_MAX = 20, 5, 200
KINDS = {"zakelijk": "Zakelijk", "woonwerk": "Woon-werk", "prive": "Privé"}

MAX_KM = 9_999_999
MIN_PASSWORD = 10
LOGIN_WINDOW = 15 * 60  # seconden
SESSION_DAYS = 90

os.umask(0o077)  # nieuwe bestanden (database, sleutels) alleen leesbaar voor de app zelf
os.makedirs(DATA_DIR, exist_ok=True)

# Beveiligingslog naar stderr, dus zichtbaar met "docker compose logs".
seclog = logging.getLogger("ritten.security")
if not seclog.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("%(asctime)s BEVEILIGING %(message)s"))
    seclog.addHandler(_handler)
    seclog.setLevel(logging.INFO)
    seclog.propagate = False


def protect_data_files():
    """Zet ook bestaande gegevensbestanden op alleen-eigenaar."""
    for name in ("ritten.db", "ritten.db-wal", "ritten.db-shm", "secret.key", "mfa.key"):
        path = os.path.join(DATA_DIR, name)
        try:
            if os.path.exists(path) and os.stat(path).st_mode & 0o077:
                os.chmod(path, 0o600)
        except OSError as error:
            seclog.warning("bestandsrechten van %s niet aangepast: %s", name, error)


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
    PERMANENT_SESSION_LIFETIME=timedelta(days=SESSION_DAYS),
    MAX_CONTENT_LENGTH=256 * 1024,
)
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    is_admin INTEGER NOT NULL DEFAULT 0,
    active INTEGER NOT NULL DEFAULT 1,
    home_address TEXT,
    email TEXT,
    mfa_enabled INTEGER NOT NULL DEFAULT 0,
    mfa_secret TEXT,
    auth_version INTEGER NOT NULL DEFAULT 0,
    trips_per_page INTEGER NOT NULL DEFAULT 20,
    mfa_last_step INTEGER NOT NULL DEFAULT 0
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
CREATE TABLE IF NOT EXISTS mfa_setup (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    secret_encrypted TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS mfa_recovery_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE (user_id, code_hash)
);
CREATE TABLE IF NOT EXISTS mfa_login_limits (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT
);
CREATE TABLE IF NOT EXISTS login_limits (
    key TEXT PRIMARY KEY,
    failed INTEGER NOT NULL,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS revoked_sessions (
    sid_hash TEXT PRIMARY KEY,
    expires_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS user_invitations (
    user_id INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    expires_at TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""


# ---------------------------------------------------------------- database

def fold(text):
    """Zoekvorm: zonder hoofdletters en accenten, postcode als '1012np'."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()
    return re.sub(r"\b(\d{4})\s+([a-z]{2})\b", r"\1\2", text)


def addr_match(text, query):
    """Alle zoekwoorden moeten in de tekst voorkomen, in willekeurige volgorde."""
    text = fold(text)
    return all(word in text for word in fold(query).replace(",", " ").split())


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
        g.db.create_function("addr_match", 2, addr_match, deterministic=True)
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.executescript(SCHEMA)
    user_columns = {row[1] for row in conn.execute("PRAGMA table_info(users)")}
    migrations = {
        "email": "TEXT",
        "mfa_enabled": "INTEGER NOT NULL DEFAULT 0",
        "mfa_secret": "TEXT",
        "auth_version": "INTEGER NOT NULL DEFAULT 0",
        "trips_per_page": f"INTEGER NOT NULL DEFAULT {PER_PAGE_DEFAULT}",
        "mfa_last_step": "INTEGER NOT NULL DEFAULT 0",
    }
    for column, declaration in migrations.items():
        if column not in user_columns:
            conn.execute(f"ALTER TABLE users ADD COLUMN {column} {declaration}")
    conn.execute("PRAGMA journal_mode = WAL")
    conn.commit()
    conn.close()


init_db()
protect_data_files()


def _mfa_cipher():
    path = os.path.join(DATA_DIR, "mfa.key")
    if not os.path.exists(path):
        conn = sqlite3.connect(DB_PATH)
        needs_existing_key = conn.execute(
            "SELECT EXISTS(SELECT 1 FROM users WHERE mfa_enabled=1) "
            "OR EXISTS(SELECT 1 FROM mfa_setup)"
        ).fetchone()[0]
        conn.close()
        if needs_existing_key:
            raise RuntimeError("MFA-sleutel ontbreekt; herstel data/mfa.key vanuit de back-up.")
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        with open(path, "rb") as key_file:
            key = key_file.read()
    else:
        key = Fernet.generate_key()
        with os.fdopen(fd, "wb") as key_file:
            key_file.write(key)
            key_file.flush()
            os.fsync(key_file.fileno())
    cipher = Fernet(key)
    conn = sqlite3.connect(DB_PATH)
    encrypted_secrets = conn.execute(
        "SELECT mfa_secret FROM users WHERE mfa_enabled=1 "
        "UNION ALL SELECT secret_encrypted FROM mfa_setup"
    ).fetchall()
    conn.close()
    for (encrypted,) in encrypted_secrets:
        if not encrypted:
            raise RuntimeError("Een MFA-sleutel ontbreekt in de database.")
        try:
            cipher.decrypt(encrypted.encode())
        except InvalidToken as error:
            raise RuntimeError("MFA-sleutel komt niet overeen met de gegevens in de database.") from error
    return cipher


MFA_CIPHER = _mfa_cipher()


def encrypt_mfa_secret(secret):
    return MFA_CIPHER.encrypt(secret.encode()).decode()


def decrypt_mfa_secret(encrypted):
    try:
        return MFA_CIPHER.decrypt(encrypted.encode()).decode()
    except InvalidToken as error:
        raise RuntimeError("MFA-sleutel komt niet overeen met de gegevens in de database.") from error


def smtp_settings():
    settings = {row["key"]: row["value"] for row in db().execute("SELECT key, value FROM app_settings")}
    encrypted_password = settings.get("smtp_password")
    host = settings.get("smtp_host", "").strip()
    return {
        "host": host,
        "port": settings.get("smtp_port", "587" if host else "25"),
        "security": settings.get("smtp_security", "starttls" if host else "none"),
        "username": settings.get("smtp_username", ""),
        "password": decrypt_mfa_secret(encrypted_password) if encrypted_password else "",
        "sender": settings.get("smtp_sender", ""),
    }


def smtp_is_configured(settings):
    return bool(settings["sender"])


def send_invitation_email(settings, recipient, name, activation_url):
    message = EmailMessage()
    message["Subject"] = "Uitnodiging voor Ritten"
    message["From"] = f"Ritten <{settings['sender']}>"
    message["To"] = recipient
    message.set_content(
        f"Hallo {name},\n\n"
        "Je bent uitgenodigd voor Ritten. Stel via de link hieronder binnen 24 uur je wachtwoord in:\n\n"
        f"{activation_url}\n\n"
        "Heb je deze uitnodiging niet verwacht, verwijder deze e-mail dan.\n"
    )
    timeout = 15
    host = settings["host"] or "localhost"
    if settings["security"] == "ssl":
        with smtplib.SMTP_SSL(
            host, int(settings["port"]), timeout=timeout, context=ssl.create_default_context()
        ) as server:
            if settings["username"]:
                server.login(settings["username"], settings["password"])
            server.send_message(message)
        return
    with smtplib.SMTP(host, int(settings["port"]), timeout=timeout) as server:
        if settings["security"] == "starttls":
            server.starttls(context=ssl.create_default_context())
        if settings["username"]:
            server.login(settings["username"], settings["password"])
        server.send_message(message)


def create_invitation(user_id):
    token = secrets.token_urlsafe(32)
    created = datetime.now()
    db().execute(
        "INSERT INTO user_invitations (user_id, token_hash, expires_at, created_at) VALUES (?,?,?,?) "
        "ON CONFLICT(user_id) DO UPDATE SET token_hash=excluded.token_hash, "
        "expires_at=excluded.expires_at, created_at=excluded.created_at",
        (user_id, hashlib.sha256(token.encode()).hexdigest(),
         (created + timedelta(hours=24)).isoformat(timespec="seconds"), created.isoformat(timespec="seconds")),
    )
    return token


def find_invitation(token):
    if not token or len(token) > 128:
        return None
    token_hash = hashlib.sha256(token.encode()).hexdigest()
    return db().execute(
        "SELECT i.*, u.email, u.name, u.is_admin FROM user_invitations i "
        "JOIN users u ON u.id=i.user_id WHERE i.token_hash=? AND u.active=0",
        (token_hash,),
    ).fetchone()


def make_recovery_codes():
    codes = [secrets.token_hex(8).upper() for _ in range(10)]
    return codes, [hashlib.sha256(code.encode()).hexdigest() for code in codes]


def verify_mfa_code(user_id, secret, submitted):
    code = submitted.strip()
    if re.fullmatch(r"[0-9]{6}", code):
        totp, current = pyotp.TOTP(secret), int(time.time()) // 30
        for step in (current - 1, current, current + 1):
            if secrets.compare_digest(totp.at(step * 30), code):
                # Elke code werkt maar één keer, ook binnen de geldigheidsduur.
                return db().execute("UPDATE users SET mfa_last_step=? WHERE id=? AND mfa_last_step<?",
                                    (step, user_id, step)).rowcount == 1
        return False
    normalized = re.sub(r"[^A-F0-9]", "", code.upper())
    if len(normalized) != 16:
        return False
    code_hash = hashlib.sha256(normalized.encode()).hexdigest()
    deleted = db().execute(
        "DELETE FROM mfa_recovery_codes WHERE user_id=? AND code_hash=?", (user_id, code_hash)
    )
    return deleted.rowcount == 1


def totp_clock_offset(secret, submitted):
    """Seconden verschil als de code wel klopt voor een ander moment (max. 10 minuten), anders None.

    Alleen voor een uitleg bij een afgekeurde code; de code wordt hiermee nooit geaccepteerd."""
    code = submitted.strip()
    if not re.fullmatch(r"[0-9]{6}", code):
        return None
    totp, current = pyotp.TOTP(secret), int(time.time()) // 30
    for distance in range(2, 21):
        for step in (-distance, distance):
            if secrets.compare_digest(totp.at((current + step) * 30), code):
                return step * 30
    return None


def safe_next(value):
    """Alleen paden binnen de app; browsers negeren tabs en lezen een backslash als '/'."""
    return value if re.fullmatch(r"/(?!/)[^\\\x00-\x20\x7f]*", value) else url_for("index")


# ---------------------------------------------------------------- beveiliging

def security_log(event, **details):
    """Eén regel per gebeurtenis; waarden als JSON zodat invoer geen logregels kan vervalsen."""
    user = g.get("user")
    if user is not None:
        details.setdefault("door", user["username"])
    details["ip"] = request.remote_addr
    seclog.info("%s %s", event, json.dumps(details, ensure_ascii=True))


COMMON_PASSWORDS = {
    "password", "passw", "wachtwoord", "welkom", "welcome", "geheim", "secret", "qwerty", "qwertyuiop", "azerty",
    "asdfghjkl", "admin", "administrator", "beheer", "beheerder", "letmein", "iloveyou", "login", "test", "testtest",
    "ritten", "changeme", "monkey", "dragon", "football", "voetbal", "ajax", "feyenoord", "amsterdam", "nederland",
    "zomer", "winter", "lente", "herfst", "summer", "spring", "abcdefghij", "wachtwoordwachtwoord", "passwordpassword",
}


def password_error(password, username=""):
    """Reden waarom een nieuw wachtwoord niet mag, of None."""
    if len(password) < MIN_PASSWORD:
        return f"Wachtwoord moet minimaal {MIN_PASSWORD} tekens zijn."
    if len(password) > 256:
        return "Wachtwoord mag maximaal 256 tekens zijn."
    letters = re.sub(r"[\W\d_]", "", password.casefold())
    own = re.sub(r"[\W\d_]", "", username.casefold())
    if not letters or letters in COMMON_PASSWORDS or (own and letters == own) or len(set(password)) < 5:
        return "Dit wachtwoord is te makkelijk te raden. Kies bijvoorbeeld een paar losse woorden achter elkaar."
    return None


def client_network():
    """IP-adres van de bezoeker; IPv6 per /64, omdat één aansluiting zo'n heel blok heeft."""
    try:
        ip = ipaddress.ip_address(request.remote_addr or "")
    except ValueError:
        return "onbekend"
    return str(ipaddress.ip_network(f"{ip}/64", strict=False)) if ip.version == 6 else str(ip)


def login_limits(username):
    net, username = client_network(), username[:200]
    return ((f"pair:{net}:{username}", 10), (f"user:{username}", 50), (f"ip:{net}", 50))


def login_blocked(username):
    return any(db().execute("SELECT 1 FROM login_limits WHERE key=? AND failed>=? AND expires_at>?",
                            (key, limit, time.time())).fetchone() for key, limit in login_limits(username))


def record_login_failure(username):
    current = time.time()
    db().execute("DELETE FROM login_limits WHERE expires_at<=?", (current,))
    for key, _limit in login_limits(username):
        db().execute("INSERT INTO login_limits (key, failed, expires_at) VALUES (?,1,?) ON CONFLICT(key) DO UPDATE "
                     "SET failed=failed+1, expires_at=excluded.expires_at", (key, current + LOGIN_WINDOW))
    db().commit()


def clear_login_failures(username, everywhere=False):
    """Na een goede login; 'everywhere' als de beheerder een nieuw wachtwoord instelt."""
    db().execute("DELETE FROM login_limits WHERE key IN (?,?)", [key for key, _limit in login_limits(username)[:2]])
    if everywhere:
        suffix = ":" + username[:200]
        db().execute("DELETE FROM login_limits WHERE key LIKE 'pair:%' AND substr(key, ?)=?", (-len(suffix), suffix))
    db().commit()


def start_session(user):
    session.clear()
    session.permanent = True
    session["uid"] = user["id"]
    session["auth_version"] = user["auth_version"]
    session["sid"] = secrets.token_urlsafe(24)
    g.user = user


def sid_hash(sid):
    return hashlib.sha256(sid.encode()).hexdigest()


def csp_nonce():
    if "csp_nonce" not in g:
        g.csp_nonce = secrets.token_urlsafe(16)
    return g.csp_nonce


@app.after_request
def security_headers(response):
    headers = response.headers
    headers.setdefault(
        "Content-Security-Policy",
        f"default-src 'none'; script-src 'nonce-{csp_nonce()}'; style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data:; connect-src 'self' https://api.pdok.nl; manifest-src 'self'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    headers.setdefault("X-Frame-Options", "DENY")
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("Referrer-Policy", "same-origin")
    headers.setdefault("Permissions-Policy", "geolocation=(self), camera=(), microphone=()")
    if request.endpoint not in ("static", "manifest"):
        headers.setdefault("Cache-Control", "no-store")
    return response


def render_account(recovery_codes=None):
    user = current_user()
    setup_secret = None
    setup_qr = None
    if not user["mfa_enabled"]:
        pending = db().execute("SELECT * FROM mfa_setup WHERE user_id=?", (user["id"],)).fetchone()
        if pending:
            created = datetime.fromisoformat(pending["created_at"])
            if datetime.now() - created > timedelta(minutes=15):
                db().execute("DELETE FROM mfa_setup WHERE user_id=?", (user["id"],))
                db().commit()
            else:
                setup_secret = decrypt_mfa_secret(pending["secret_encrypted"])
                provisioning_uri = pyotp.TOTP(setup_secret).provisioning_uri(
                    name=user["username"], issuer_name="Ritten"
                )
                qr = qrcode.QRCode(box_size=6, border=4)
                qr.add_data(provisioning_uri)
                qr.make(fit=True)
                qr_svg = qr.make_image(image_factory=SvgPathImage).to_string()
                setup_qr = "data:image/svg+xml;base64," + base64.b64encode(qr_svg).decode("ascii")
    response = make_response(render_template(
        "account.html", mfa_setup_secret=setup_secret, mfa_setup_qr=setup_qr,
        recovery_codes=recovery_codes, per_page_min=PER_PAGE_MIN, per_page_max=PER_PAGE_MAX
    ))
    response.headers["Cache-Control"] = "no-store"
    return response


def record_mfa_failure(user_id):
    lock_time = (datetime.now() + timedelta(minutes=5)).isoformat(timespec="seconds")
    db().execute(
        "INSERT INTO mfa_login_limits (user_id, failed_attempts, locked_until) VALUES (?,1,NULL) "
        "ON CONFLICT(user_id) DO UPDATE SET failed_attempts=mfa_login_limits.failed_attempts+1, "
        "locked_until=CASE WHEN mfa_login_limits.failed_attempts+1>=5 THEN ? ELSE NULL END",
        (user_id, lock_time),
    )
    failures = db().execute(
        "SELECT failed_attempts FROM mfa_login_limits WHERE user_id=?", (user_id,)
    ).fetchone()["failed_attempts"]
    db().commit()
    return failures >= 5


def mfa_login_locked(user_id):
    row = db().execute("SELECT * FROM mfa_login_limits WHERE user_id=?", (user_id,)).fetchone()
    if not row or not row["locked_until"]:
        return False
    if datetime.fromisoformat(row["locked_until"]) > datetime.now():
        return True
    db().execute("DELETE FROM mfa_login_limits WHERE user_id=?", (user_id,))
    db().commit()
    return False


def now():
    return datetime.now().isoformat(timespec="seconds")


def parse_date(value, field):
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError):
        raise ValueError(f"Ongeldige datum bij '{field}'.")
    if not 1950 <= parsed.year <= 2100:
        raise ValueError(f"Ongeldige datum bij '{field}'.")
    return parsed.isoformat()


def parse_int(value, field, minimum=0):
    try:
        n = int(str(value).replace(".", "").strip())
    except (TypeError, ValueError):
        raise ValueError(f"'{field}' moet een heel getal zijn.")
    if n < minimum:
        raise ValueError(f"'{field}' mag niet kleiner zijn dan {minimum}.")
    if n > MAX_KM:
        raise ValueError(f"'{field}' is te groot.")
    return n


# ---------------------------------------------------------------- auth + csrf

def current_user():
    uid = session.get("uid")
    if not uid:
        return None
    if "user" not in g:
        user = db().execute("SELECT * FROM users WHERE id=? AND active=1", (uid,)).fetchone()
        sid = session.get("sid")
        # Sessies van vóór 1.0.2 hebben geen sid en kunnen niet worden ingetrokken: opnieuw inloggen.
        revoked = not sid or db().execute(
            "SELECT 1 FROM revoked_sessions WHERE sid_hash=?", (sid_hash(sid),)).fetchone()
        if user and (revoked or session.get("auth_version") != user["auth_version"]):
            session.clear()
            user = None
        g.user = user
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
        if not sent or not expected or not secrets.compare_digest(sent.encode(), expected.encode()):
            abort(400, "Formulier verlopen, probeer opnieuw.")
        for field, value in request.form.items(multi=True):
            if len(value) > 2000:
                abort(400, "Een van de velden is te lang (maximaal 2000 tekens).")
            if "password" not in field and re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", value):
                abort(400, "Een van de velden bevat ongeldige tekens.")


@app.context_processor
def inject():
    return {"csrf_token": csrf_token, "user": current_user(), "KINDS": KINDS, "VERSION": VERSION,
            "csp_nonce": csp_nonce, "min_password": MIN_PASSWORD}


@app.template_filter("nl_date")
def nl_date(value):
    if not value:
        return ""
    return date.fromisoformat(value).strftime("%d-%m-%Y")


@app.template_filter("km")
def km_filter(value):
    return f"{int(value or 0):,}".replace(",", ".")


DUMMY_HASH = generate_password_hash(secrets.token_hex(16))


@app.route("/setup", methods=["GET", "POST"])
def setup():
    if db().execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        return redirect(url_for("login"))
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        name = request.form.get("name", "").strip()
        password = request.form.get("password", "")
        error = "Vul alles in." if not username or not name else password_error(password, username)
        if error:
            flash(error, "error")
        else:
            db().execute("INSERT INTO users (username, name, password_hash, is_admin) VALUES (?,?,?,1)",
                         (username, name, generate_password_hash(password)))
            db().commit()
            security_log("eerste_beheerder_aangemaakt", gebruiker=username)
            flash("Beheerder aangemaakt. Log nu in.", "ok")
            return redirect(url_for("login"))
    return render_template("setup.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if not db().execute("SELECT COUNT(*) FROM users").fetchone()[0]:
        return redirect(url_for("setup"))
    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        if login_blocked(username):
            security_log("login_geblokkeerd")
            flash("Te veel mislukte pogingen. Probeer het over een kwartier opnieuw.", "error")
            return render_template("login.html"), 429
        row = db().execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()
        # Ook bij een onbekende naam een hash berekenen, zodat de antwoordtijd niets verraadt.
        valid = check_password_hash(row["password_hash"] if row else DUMMY_HASH, request.form.get("password", ""))
        if row and valid:
            clear_login_failures(username)
            session.clear()
            if row["mfa_enabled"]:
                session["mfa_pending_uid"] = row["id"]
                session["mfa_started"] = time.time()
                session["mfa_next"] = safe_next(request.args.get("next", ""))
                return redirect(url_for("mfa_verify"))
            start_session(row)
            security_log("login_gelukt")
            return redirect(safe_next(request.args.get("next", "")))
        record_login_failure(username)
        security_log("login_mislukt", gebruiker=username if row else "(onbekend)")
        flash("Onjuiste gebruikersnaam of wachtwoord.", "error")
    return render_template("login.html")


@app.route("/mfa/verify", methods=["GET", "POST"])
def mfa_verify():
    pending_uid = session.get("mfa_pending_uid")
    try:
        started = float(session.get("mfa_started", 0))
    except (TypeError, ValueError):
        started = 0
    if not pending_uid or not started:
        return redirect(url_for("login"))
    if time.time() - started > 300:
        session.clear()
        flash("De MFA-aanmelding is verlopen. Log opnieuw in.", "error")
        return redirect(url_for("login"))
    user = db().execute("SELECT * FROM users WHERE id=? AND active=1", (pending_uid,)).fetchone()
    if not user or not user["mfa_enabled"]:
        session.clear()
        return redirect(url_for("login"))

    locked = mfa_login_locked(user["id"])
    if request.method == "POST":
        if locked:
            flash("Te veel onjuiste codes. Probeer het over vijf minuten opnieuw.", "error")
            return _render_mfa_verify(locked=True, status=429)
        secret = decrypt_mfa_secret(user["mfa_secret"])
        if verify_mfa_code(user["id"], secret, request.form.get("code", "")):
            db().execute("DELETE FROM mfa_login_limits WHERE user_id=?", (user["id"],))
            db().commit()
            next_url = session.get("mfa_next", url_for("index"))
            start_session(user)
            security_log("login_gelukt", mfa=True)
            return redirect(next_url)
        locked = record_mfa_failure(user["id"])
        # Een klokverschil komt hier alleen in de log; op het scherm zou het helpen bij het raden van codes.
        security_log("mfa_code_onjuist", gebruiker=user["username"], geblokkeerd=locked,
                     klokverschil_seconden=totp_clock_offset(secret, request.form.get("code", "")))
        flash(
            "Te veel onjuiste codes. Probeer het over vijf minuten opnieuw."
            if locked else "De verificatiecode klopt niet of is al gebruikt.",
            "error",
        )
    return _render_mfa_verify(locked=locked)


def _render_mfa_verify(locked=False, status=200):
    response = make_response(render_template("mfa_verify.html", locked=locked), status)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/logout", methods=["POST"])
def logout():
    if current_user():
        # Trek de sessie ook op de server in, zodat een gekopieerde cookie niet meer werkt.
        db().execute("DELETE FROM revoked_sessions WHERE expires_at<=?", (time.time(),))
        db().execute("INSERT OR IGNORE INTO revoked_sessions (sid_hash, expires_at) VALUES (?,?)",
                     (sid_hash(session["sid"]), time.time() + (SESSION_DAYS + 1) * 86400))
        db().commit()
        security_log("uitgelogd")
    session.clear()
    return redirect(url_for("login"))


@app.route("/uitnodiging/<token>", methods=["GET", "POST"])
def accept_invitation(token):
    invitation = find_invitation(token)
    if not invitation:
        response = make_response(render_template("invite.html", invitation=None), 410)
        response.headers["Cache-Control"] = "no-store"
        return response
    expires_at = datetime.fromisoformat(invitation["expires_at"])
    if expires_at <= datetime.now():
        response = make_response(render_template("invite.html", invitation=None, expired=True), 410)
        response.headers["Cache-Control"] = "no-store"
        return response
    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")
        error = password_error(password, invitation["email"] or "")
        if error:
            flash(error, "error")
        elif password != confirm:
            flash("De wachtwoorden zijn niet gelijk.", "error")
        else:
            db().execute(
                "UPDATE users SET password_hash=?, active=1 WHERE id=? AND active=0",
                (generate_password_hash(password), invitation["user_id"]),
            )
            db().execute("DELETE FROM user_invitations WHERE user_id=?", (invitation["user_id"],))
            db().commit()
            security_log("account_geactiveerd", gebruiker=invitation["email"])
            flash("Account geactiveerd. Je kunt nu inloggen.", "ok")
            return redirect(url_for("login"))
    response = make_response(render_template("invite.html", invitation=invitation, expired=False))
    response.headers["Cache-Control"] = "no-store"
    return response


@app.route("/account", methods=["GET", "POST"])
@login_required
def account():
    u = current_user()
    if request.method == "POST":
        home = request.form.get("home_address", "").strip()
        try:
            per_page = parse_int(request.form.get("trips_per_page", u["trips_per_page"]),
                                 "Ritten per pagina", PER_PAGE_MIN)
            if per_page > PER_PAGE_MAX:
                raise ValueError(f"'Ritten per pagina' mag niet groter zijn dan {PER_PAGE_MAX}.")
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("account"))
        db().execute("UPDATE users SET home_address=?, trips_per_page=? WHERE id=?", (home, per_page, u["id"]))
        new = request.form.get("new_password", "")
        if new:
            if not check_password_hash(u["password_hash"], request.form.get("old_password", "")):
                flash("Huidig wachtwoord klopt niet.", "error")
                return redirect(url_for("account"))
            error = password_error(new, u["username"])
            if error:
                flash(error, "error")
                return redirect(url_for("account"))
            db().execute(
                "UPDATE users SET password_hash=?, auth_version=auth_version+1 WHERE id=?",
                (generate_password_hash(new), u["id"]),
            )
            session["auth_version"] = u["auth_version"] + 1
            security_log("wachtwoord_gewijzigd")
        db().commit()
        flash("Opgeslagen.", "ok")
        return redirect(url_for("account"))
    return render_account()


@app.route("/account/mfa", methods=["POST"])
@login_required
def account_mfa():
    user = current_user()
    action = request.form.get("action")
    password = request.form.get("password", "")

    if action == "start":
        if user["mfa_enabled"]:
            flash("MFA is al ingeschakeld.", "error")
        elif not check_password_hash(user["password_hash"], password):
            flash("Huidig wachtwoord klopt niet.", "error")
        else:
            secret = pyotp.random_base32()
            db().execute(
                "INSERT OR REPLACE INTO mfa_setup (user_id, secret_encrypted, created_at) VALUES (?,?,?)",
                (user["id"], encrypt_mfa_secret(secret), now()),
            )
            db().commit()
            flash("Voer de code uit je authenticator-app in om MFA te activeren.", "ok")

    elif action == "enable":
        pending = db().execute("SELECT * FROM mfa_setup WHERE user_id=?", (user["id"],)).fetchone()
        if not pending or datetime.now() - datetime.fromisoformat(pending["created_at"]) > timedelta(minutes=15):
            db().execute("DELETE FROM mfa_setup WHERE user_id=?", (user["id"],))
            db().commit()
            flash("De MFA-instelling is verlopen. Begin opnieuw.", "error")
        else:
            secret = decrypt_mfa_secret(pending["secret_encrypted"])
            code = request.form.get("code", "").strip()
            if not re.fullmatch(r"\d{6}", code) or not pyotp.TOTP(secret).verify(code, valid_window=1):
                offset = totp_clock_offset(secret, code)
                if offset is None:
                    flash("De verificatiecode klopt niet. Probeer het opnieuw.", "error")
                else:
                    security_log("klok_loopt_niet_gelijk", verschil_seconden=offset)
                    flash(f"De klok van de server en die van je telefoon lopen ongeveer {abs(offset)} seconden uiteen, "
                          "of je gebruikte een oude code. Probeer een nieuwe code. Lukt dat niet, zet dan op beide de "
                          "tijd op automatisch.", "error")
            else:
                codes, hashes = make_recovery_codes()
                db().execute(
                    "UPDATE users SET mfa_enabled=1, mfa_secret=?, auth_version=auth_version+1 WHERE id=?",
                    (encrypt_mfa_secret(secret), user["id"]),
                )
                db().execute("DELETE FROM mfa_setup WHERE user_id=?", (user["id"],))
                db().execute("DELETE FROM mfa_recovery_codes WHERE user_id=?", (user["id"],))
                db().executemany(
                    "INSERT INTO mfa_recovery_codes (user_id, code_hash, created_at) VALUES (?,?,?)",
                    [(user["id"], code_hash, now()) for code_hash in hashes],
                )
                db().commit()
                session["auth_version"] = user["auth_version"] + 1
                g.user = db().execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
                security_log("mfa_ingeschakeld")
                flash("MFA is ingeschakeld. Bewaar de herstelcodes veilig.", "ok")
                return render_account(recovery_codes=codes)

    elif action in ("disable", "regenerate"):
        if not user["mfa_enabled"]:
            flash("MFA is niet ingeschakeld.", "error")
        elif not check_password_hash(user["password_hash"], password):
            flash("Huidig wachtwoord klopt niet.", "error")
        elif not verify_mfa_code(user["id"], decrypt_mfa_secret(user["mfa_secret"]),
                                 request.form.get("code", "")):
            security_log("mfa_code_onjuist", actie=action)
            flash("De authenticator- of herstelcode klopt niet of is al gebruikt.", "error")
        elif action == "disable":
            db().execute(
                "UPDATE users SET mfa_enabled=0, mfa_secret=NULL, auth_version=auth_version+1 WHERE id=?",
                (user["id"],),
            )
            db().execute("DELETE FROM mfa_recovery_codes WHERE user_id=?", (user["id"],))
            db().execute("DELETE FROM mfa_setup WHERE user_id=?", (user["id"],))
            db().execute("DELETE FROM mfa_login_limits WHERE user_id=?", (user["id"],))
            db().commit()
            session["auth_version"] = user["auth_version"] + 1
            g.user = db().execute("SELECT * FROM users WHERE id=?", (user["id"],)).fetchone()
            security_log("mfa_uitgeschakeld")
            flash("MFA is uitgeschakeld.", "ok")
        else:
            codes, hashes = make_recovery_codes()
            db().execute("DELETE FROM mfa_recovery_codes WHERE user_id=?", (user["id"],))
            db().executemany(
                "INSERT INTO mfa_recovery_codes (user_id, code_hash, created_at) VALUES (?,?,?)",
                [(user["id"], code_hash, now()) for code_hash in hashes],
            )
            db().commit()
            security_log("herstelcodes_vernieuwd")
            flash("De oude herstelcodes zijn ongeldig. Bewaar deze nieuwe codes veilig.", "ok")
            return render_account(recovery_codes=codes)

    elif action == "cancel":
        db().execute("DELETE FROM mfa_setup WHERE user_id=?", (user["id"],))
        db().commit()
        flash("MFA-instelling geannuleerd.", "ok")
    else:
        abort(400, "Onbekende MFA-actie.")

    return redirect(url_for("account") + "#mfa")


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
            uid = f.get("owner_id", type=int)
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


def trip_filter(uid, year):
    """Zoekopdracht uit de URL als (zoekvelden, WHERE, parameters); zonder zoekopdracht geldt het gekozen jaar."""
    search = {}
    query = request.args.get("q", "").strip()[:200]
    if query:
        search["q"] = query
    for key, label in (("van", "Van"), ("tot", "Tot en met")):
        if request.args.get(key):
            try:
                search[key] = parse_date(request.args[key], label)
            except ValueError as e:
                flash(str(e), "error")
    if not search:
        return search, f"{TRIP_ACCESS} AND substr(t.date,1,4)=:y", {"uid": uid, "y": year}
    where, params = [TRIP_ACCESS], {"uid": uid, **search}
    if query:
        # Ook zoeken op de naam van een opgeslagen adres, bijv. "Klant Jansen".
        match = ["addr_match(t.from_addr, :q)", "addr_match(t.to_addr, :q)"]
        for i, a in enumerate(a for a in saved_addresses(uid) if addr_match(a["label"], query)):
            params[f"a{i}"] = a["address"]
            match.append(f":a{i} IN (t.from_addr, t.to_addr)")
        where.append("(" + " OR ".join(match) + ")")
    if "van" in search:
        where.append("t.date >= :van")
    if "tot" in search:
        where.append("t.date <= :tot")
    if search.get("van", "") > search.get("tot", "9999"):
        flash("De begindatum ligt na de einddatum.", "error")
    return search, " AND ".join(where), params


@app.route("/")
@login_required
def index():
    uid = current_user()["id"]
    year = request.args.get("jaar", str(date.today().year))
    if not year.isdigit():
        year = str(date.today().year)
    search, where, params = trip_filter(uid, year)
    count, found_km = db().execute(
        f"SELECT COUNT(*), COALESCE(SUM(t.end_km - t.start_km), 0) FROM trips t WHERE {where}", params).fetchone()
    per_page = current_user()["trips_per_page"]
    pages = max(1, -(-count // per_page))
    page = min(max(request.args.get("pagina", 1, type=int), 1), pages)
    trips = db().execute(
        "SELECT t.*, v.kenteken, d.name AS driver_name FROM trips t JOIN vehicles v ON v.id=t.vehicle_id "
        f"JOIN users d ON d.id=t.user_id WHERE {where} "
        "ORDER BY t.date DESC, t.start_km DESC, t.id DESC LIMIT :limit OFFSET :offset",
        {**params, "limit": per_page, "offset": (page - 1) * per_page}).fetchall()
    # Jaartotalen gaan altijd over het hele jaar, niet alleen over de getoonde pagina.
    totals = {k: 0 for k in KINDS}
    detour = 0
    for kind, km, kind_detour in db().execute(
            "SELECT t.kind, SUM(t.end_km - t.start_km), SUM(t.detour_km) FROM trips t "
            f"WHERE {TRIP_ACCESS} AND substr(t.date,1,4)=:y GROUP BY t.kind", {"uid": uid, "y": year}):
        totals[kind] += km
        detour += kind_detour
    private_total = totals["prive"] + detour
    years = [r[0] for r in db().execute(
        f"SELECT DISTINCT substr(t.date,1,4) FROM trips t WHERE {TRIP_ACCESS} ORDER BY 1 DESC", {"uid": uid})]
    if str(date.today().year) not in years:
        years.insert(0, str(date.today().year))
    has_vehicle = bool(user_vehicles(uid))
    return render_template("index.html", trips=trips, totals=totals, detour=detour,
                           private_total=private_total, year=year, years=years, has_vehicle=has_vehicle,
                           search=search, count=count, found_km=found_km, page=page, pages=pages,
                           page_args=search or {"jaar": year})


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


def valid_email(value):
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value))


def save_smtp_settings(form):
    host = form.get("smtp_host", "").strip()
    sender = form.get("smtp_sender", "").strip().lower()
    username = form.get("smtp_username", "").strip()
    password = form.get("smtp_password", "")
    security = form.get("smtp_security", "starttls" if host else "none")
    port_text = form.get("smtp_port", "587" if host else "25").strip()
    current = smtp_settings()

    if not host and not sender:
        db().execute("DELETE FROM app_settings WHERE key LIKE 'smtp_%'")
        db().commit()
        return None
    if not sender or not valid_email(sender):
        return "Vul een geldig afzenderadres in."
    try:
        port = int(port_text)
    except ValueError:
        return "De SMTP-poort moet een getal tussen 1 en 65535 zijn."
    if not 1 <= port <= 65535:
        return "De SMTP-poort moet een getal tussen 1 en 65535 zijn."
    if security not in ("starttls", "ssl", "none"):
        return "Kies STARTTLS, SSL/TLS of geen versleuteling."
    clear_password = bool(form.get("clear_smtp_password"))
    if clear_password and password:
        return "Kies óf een nieuw SMTP-wachtwoord óf wis het opgeslagen wachtwoord."
    if username and not (password or (current["password"] and not clear_password)):
        return "Vul het SMTP-wachtwoord in of wis de SMTP-gebruikersnaam."
    if password and not username:
        return "Vul ook de SMTP-gebruikersnaam in voor dit wachtwoord."
    if security == "none" and username:
        return "SMTP-authenticatie vereist STARTTLS of SSL/TLS."

    values = {
        "smtp_host": host,
        "smtp_port": str(port),
        "smtp_security": security,
        "smtp_username": username,
        "smtp_sender": sender,
    }
    if password:
        values["smtp_password"] = encrypt_mfa_secret(password)
    elif clear_password:
        db().execute("DELETE FROM app_settings WHERE key='smtp_password'")
    for key, value in values.items():
        db().execute(
            "INSERT INTO app_settings (key, value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
    db().commit()
    return None


def mail_invitation(user_id, recipient, name):
    settings = smtp_settings()
    if not smtp_is_configured(settings):
        raise ValueError("Configureer eerst een geldig afzenderadres in Beheer.")
    token = create_invitation(user_id)
    activation_url = url_for("accept_invitation", token=token, _external=True)
    send_invitation_email(settings, recipient, name, activation_url)


# ---------------------------------------------------------------- export

@app.route("/export")
@login_required
def export():
    u = current_user()
    year = request.args.get("jaar", type=int) or date.today().year
    if not 1950 <= year <= 2100:
        abort(400, "Ongeldig jaar.")
    target = u
    if request.args.get("gebruiker", type=int) and u["is_admin"]:
        target = db().execute("SELECT * FROM users WHERE id=?", (request.args.get("gebruiker", type=int),)).fetchone()
        if not target:
            abort(404)
        security_log("export_van_gebruiker", gebruiker=target["username"], jaar=year)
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
        if action == "save_smtp":
            error = save_smtp_settings(request.form)
            if error:
                flash(error, "error")
            else:
                security_log("smtp_gewijzigd")
                flash("SMTP-instellingen opgeslagen.", "ok")
            return redirect(url_for("admin") + "#email")
        if action == "create":
            username = request.form.get("username", "").strip().lower()
            name = request.form.get("name", "").strip()
            password = request.form.get("password", "")
            if not name or not username:
                flash("Vul een naam en gebruikersnaam in.", "error")
            elif password_error(password, username):
                flash(password_error(password, username), "error")
            elif db().execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
                flash("Deze gebruikersnaam bestaat al.", "error")
            else:
                db().execute(
                    "INSERT INTO users (username, name, password_hash, is_admin, active) "
                    "VALUES (?,?,?,?,1)",
                    (username, name, generate_password_hash(password),
                     1 if request.form.get("is_admin") else 0),
                )
                db().commit()
                security_log("gebruiker_aangemaakt", gebruiker=username, beheerder=bool(request.form.get("is_admin")))
                flash(f"Gebruiker {username} aangemaakt.", "ok")
            return redirect(url_for("admin"))
        if action == "resend_invite":
            uid = request.form.get("uid", type=int)
            invite_user = db().execute(
                "SELECT id, name, email FROM users WHERE id=? AND active=0 AND email IS NOT NULL", (uid,)
            ).fetchone()
            if not invite_user:
                flash("Deze gebruiker heeft geen openstaande uitnodiging.", "error")
            elif not smtp_is_configured(smtp_settings()):
                flash("Stel eerst een geldig afzenderadres in bij E-mail.", "error")
            else:
                try:
                    mail_invitation(invite_user["id"], invite_user["email"], invite_user["name"])
                    db().commit()
                    flash(f"Uitnodiging opnieuw verstuurd naar {invite_user['email']}.", "ok")
                except (OSError, smtplib.SMTPException, ValueError):
                    db().rollback()
                    app.logger.exception("Kon de gebruikersuitnodiging niet opnieuw versturen.")
                    flash("Uitnodiging versturen is mislukt. Controleer de SMTP-instellingen en serverlog.", "error")
            return redirect(url_for("admin"))
        else:
            uid = request.form.get("uid", type=int)
            target = db().execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            if not target:
                abort(404)
            if uid == current_user()["id"] and action in ("toggle", "toggle_admin"):
                flash("Je kunt jezelf niet uitschakelen of je beheerrechten afnemen.", "error")
            elif action == "reset":
                pw = request.form.get("password", "")
                if password_error(pw, target["username"]):
                    flash(password_error(pw, target["username"]), "error")
                else:
                    db().execute(
                        "UPDATE users SET password_hash=?, auth_version=auth_version+1 WHERE id=?",
                        (generate_password_hash(pw), uid),
                    )
                    clear_login_failures(target["username"], everywhere=True)
                    security_log("wachtwoord_gereset", gebruiker=target["username"])
                    flash("Wachtwoord gewijzigd.", "ok")
            elif action == "toggle":
                db().execute("UPDATE users SET active=1-active WHERE id=?", (uid,))
                security_log("gebruiker_in_of_uitgeschakeld", gebruiker=target["username"], actief=not target["active"])
            elif action == "toggle_admin":
                db().execute("UPDATE users SET is_admin=1-is_admin WHERE id=?", (uid,))
                security_log("beheerrecht_gewijzigd", gebruiker=target["username"], beheerder=not target["is_admin"])
        db().commit()
        return redirect(url_for("admin"))
    users = db().execute(
        "SELECT u.*, (SELECT COUNT(*) FROM trips t WHERE t.user_id=u.id) n, "
        "(SELECT expires_at FROM user_invitations i WHERE i.user_id=u.id) invite_expires "
        "FROM users u ORDER BY u.name").fetchall()
    all_vehicles = db().execute(
        "SELECT v.*, o.name AS owner_name, (SELECT group_concat(u.name, ', ') FROM vehicle_drivers d "
        "JOIN users u ON u.id=d.user_id WHERE d.vehicle_id=v.id) AS drivers "
        "FROM vehicles v JOIN users o ON o.id=v.user_id ORDER BY v.end_date IS NOT NULL, v.kenteken").fetchall()
    settings = smtp_settings()
    mail_settings = {key: value for key, value in settings.items() if key != "password"}
    mail_settings["password_set"] = bool(settings["password"])
    mail_settings["configured"] = smtp_is_configured(settings)
    return render_template(
        "admin.html", users=users, year=date.today().year, vehicles=all_vehicles,
        mail_settings=mail_settings,
    )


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


@app.errorhandler(413)
def too_large(_e):
    return render_template("error.html", msg="Het formulier is te groot."), 413


@app.errorhandler(OverflowError)
def number_too_large(_e):
    """Getallen buiten het bereik van de database, bijvoorbeeld een onzinnig id in de URL."""
    return render_template("error.html", msg="Ongeldige waarde."), 400


@app.errorhandler(500)
def server_error(_e):
    return "Er ging iets mis. Probeer het opnieuw; blijft het fout gaan, kijk dan in de serverlog.", 500


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=8000)

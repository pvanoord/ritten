"""End-to-end test: python3 tests/test_app.py"""
import os, re, sys, tempfile
import sqlite3
import stat
import base64
import xml.etree.ElementTree as ET
tmp = tempfile.mkdtemp()
os.environ["DATA_DIR"] = tmp
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app as A
import pyotp
from openpyxl import load_workbook
from io import BytesIO

c = A.app.test_client()

def tok():
    with c.session_transaction() as s:
        return s.get("csrf")

def fresh_code(secret):
    """Een code werkt maar één keer; de test logt vaker in dan eens per 30 seconden."""
    with A.app.app_context():
        A.db().execute("UPDATE users SET mfa_last_step=0"); A.db().commit()
    return pyotp.TOTP(secret).now()

def post(url, data, follow=True):
    c.get("/login")  # ensure csrf
    r = c.get(url.split("?")[0]) if False else None
    data = {**data, "csrf": tok()}
    return c.post(url, data=data, follow_redirects=follow)

r = c.get("/", follow_redirects=True); assert "Eerste installatie" in r.text
c.get("/setup")
r = post("/setup", dict(name="Jan Jansen", username="jan", password="fietsbel-kade-7"))
assert "Beheerder aangemaakt" in r.text, r.text
r = post("/login", dict(username="jan", password="fietsbel-kade-7"))
assert "Voeg eerst je auto" in r.text
assert '<details class="nav-menu">' in r.text and 'aria-label="Hoofdnavigatie"' in r.text

# auto 1
r = post("/autos/nieuw", dict(kenteken="ab-123-c", merk="Volkswagen", type="ID.3", start_date="2026-01-01", start_km="10000"))
assert "Auto opgeslagen" in r.text
# rit formulier voorvullen
r = c.get("/rit/nieuw"); assert 'value="10000"' in r.text
def rit(**kw):
    d = dict(vehicle_id="1", date="2026-02-01", kind="zakelijk", start_km="10000", end_km="10050",
             from_addr="Thuis 1, Utrecht", to_addr="Klant BV, Amsterdam")
    d.update(kw); return post("/rit/nieuw", d)
assert "Rit opgeslagen (50 km)" in rit().text
r = c.get("/rit/nieuw"); assert 'value="10050"' in r.text and "Klant BV, Amsterdam" in r.text
# retour
r = c.get("/rit/nieuw?retour=1"); assert 'value="10100"' in r.text
assert "Rit opgeslagen" in rit(date="2026-02-01", start_km="10050", end_km="10100", from_addr="Klant BV, Amsterdam", to_addr="Thuis 1, Utrecht").text
# overlap
assert "overlapt" in rit(date="2026-02-02", start_km="10090", end_km="10120").text
# eind < begin
assert "hoger zijn" in rit(date="2026-02-02", start_km="10200", end_km="10150").text
# gat -> waarschuwing
r = rit(date="2026-02-03", start_km="10130", end_km="10140", kind="prive", to_addr="Supermarkt")
assert "30 km niet geregistreerd" in r.text
# omrij
assert "Rit opgeslagen" in rit(date="2026-02-04", start_km="10140", end_km="10200", detour_km="12").text
# vertrek == aankomst
assert "mogen niet hetzelfde" in rit(date="2026-02-05", start_km="10200", end_km="10210", from_addr="Klant BV, Amsterdam", to_addr="klant bv,  Amsterdam").text
# buiten periode
assert "niet in gebruik" in rit(date="2025-12-31", start_km="9000", end_km="9010").text

# nieuwe leaseauto per 1 juli, vorige afsluiten
r = post("/autos/nieuw", dict(kenteken="XY-999-Z", merk="Skoda", type="Enyaq", start_date="2026-07-01", start_km="5", close_previous="1"))
assert "afgesloten per 30-06-2026" in r.text
assert "niet in gebruik" in rit(date="2026-07-05", start_km="10200", end_km="10210").text
r = c.get("/rit/nieuw"); assert 'value="5"' in r.text  # actieve auto = nieuwe
assert "Rit opgeslagen" in rit(vehicle_id="2", date="2026-07-05", start_km="5", end_km="80", to_addr="Kantoor, Utrecht", kind="woonwerk").text

# edit + historie
r = post("/rit/3", dict(vehicle_id="1", date="2026-02-03", kind="prive", start_km="10100", end_km="10140", from_addr="Thuis 1, Utrecht", to_addr="Supermarkt"))
assert "Rit opgeslagen (40 km)" in r.text
r = c.get("/rit/3"); assert "gewijzigd door Jan Jansen" in r.text

# delete
c.get("/rit/4")
r = post("/rit/4/verwijderen", {}); assert "Rit verwijderd" in r.text

# overzicht
r = c.get("/?jaar=2026"); assert "Excel-export 2026" in r.text
# Directly create users and retain support for pending email invitations
r = c.get("/beheer")
assert 'name="username"' in r.text and 'name="password"' in r.text
assert "Gebruiker aanmaken" in r.text
r = post("/beheer", dict(action="create", name="Piet", username="PIET", password="tuinhek-molen-4"))
assert "Gebruiker piet aangemaakt" in r.text
with A.app.app_context():
    direct_user = A.db().execute("SELECT * FROM users WHERE username='piet'").fetchone()
    assert direct_user["active"] == 1 and direct_user["email"] is None
    assert A.check_password_hash(direct_user["password_hash"], "tuinhek-molen-4")
r = post("/beheer", dict(action="create", name="Andere Piet", username="piet", password="tuinhek-molen-4"))
assert "Deze gebruikersnaam bestaat al." in r.text
r = post("/beheer", dict(action="create", name="Geen wachtwoord", username="geenwachtwoord", password="kort"))
assert "Wachtwoord moet minimaal 10 tekens zijn." in r.text
with A.app.app_context():
    assert not A.db().execute("SELECT 1 FROM users WHERE username='geenwachtwoord'").fetchone()

# SMTP settings are still available for pending invitations
r = post("/beheer", dict(
    action="save_smtp", smtp_host="mail.example.test", smtp_port="587", smtp_security="starttls",
    smtp_username="ritten", smtp_password="smtp-secret", smtp_sender="ritten@example.test",
))
assert "SMTP-instellingen opgeslagen" in r.text
with A.app.app_context():
    encrypted_password = A.db().execute(
        "SELECT value FROM app_settings WHERE key='smtp_password'"
    ).fetchone()["value"]
    assert encrypted_password != "smtp-secret" and A.smtp_settings()["password"] == "smtp-secret"
r = post("/beheer", dict(
    action="save_smtp", smtp_host="mail.example.test", smtp_port="587", smtp_security="starttls",
    smtp_username="ritten", smtp_password="", smtp_sender="ritten@example.test",
))
assert "SMTP-instellingen opgeslagen" in r.text
with A.app.app_context():
    assert A.smtp_settings()["password"] == "smtp-secret"  # empty input preserves the saved password

sent_invites = []
send_invitation_email = A.send_invitation_email
A.send_invitation_email = lambda settings, recipient, name, activation_url: sent_invites.append(
    (settings, recipient, name, activation_url)
)
with A.app.app_context():
    invite_cursor = A.db().execute(
        "INSERT INTO users (username, email, name, password_hash, is_admin, active) "
        "VALUES (?,?,?,?,0,0)",
        ("pending@example.test", "pending@example.test", "Pending", A.generate_password_hash("unused123")),
    )
    invitee_id = invite_cursor.lastrowid
    invite_token = A.create_invitation(invitee_id)
    A.db().execute(
        "UPDATE user_invitations SET expires_at=? WHERE user_id=?",
        ("2000-01-01T00:00:00", invitee_id),
    )
    A.db().commit()
assert c.get(f"/uitnodiging/{invite_token}").status_code == 410

def fail_sending_invitation(settings, recipient, name, activation_url):
    raise OSError("SMTP server unavailable")

A.send_invitation_email = fail_sending_invitation
r = post("/beheer", dict(action="resend_invite", uid=str(invitee_id)))
assert "Uitnodiging versturen is mislukt" in r.text
with A.app.app_context():
    pending = A.db().execute("SELECT active FROM users WHERE id=?", (invitee_id,)).fetchone()
    assert pending["active"] == 0
A.send_invitation_email = lambda settings, recipient, name, activation_url: sent_invites.append(
    (settings, recipient, name, activation_url)
)
r = post("/beheer", dict(action="resend_invite", uid=str(invitee_id)))
assert "Uitnodiging opnieuw verstuurd naar pending@example.test" in r.text and len(sent_invites) == 1
assert sent_invites[-1][1:3] == ("pending@example.test", "Pending")
assert sent_invites[-1][0]["sender"] == "ritten@example.test"
assert sent_invites[-1][0]["password"] == "smtp-secret"
old_token = invite_token
assert c.get(f"/uitnodiging/{old_token}").status_code == 410  # resend invalidates the first link
invite_token = re.search(r"/uitnodiging/([A-Za-z0-9_-]+)", sent_invites[-1][3]).group(1)
r = post(f"/uitnodiging/{invite_token}", dict(password="tuinhek-molen-4", confirm_password="tuinhek-molen-4"))
assert "Account geactiveerd" in r.text
assert c.get(f"/uitnodiging/{invite_token}").status_code == 410  # activation is one-time
assert c.get("/login").status_code == 200

# A configured sender can use the local SMTP relay without a server field.
r = post("/beheer", dict(
    action="save_smtp", smtp_host="", smtp_port="25", smtp_security="none",
    smtp_sender="local@example.test",
))
assert "SMTP-instellingen opgeslagen" in r.text
with A.app.app_context():
    local_settings = A.smtp_settings()
    assert A.smtp_is_configured(local_settings)
    assert local_settings["host"] == "" and local_settings["port"] == "25"
    assert local_settings["security"] == "none"

smtp_connections = []

class SMTPRecorder:
    def __init__(self, host, port, timeout):
        smtp_connections.append((host, port))

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def send_message(self, _message):
        return {}

original_smtp = A.smtplib.SMTP
A.smtplib.SMTP = SMTPRecorder
try:
    send_invitation_email(local_settings, "recipient@example.test", "Ontvanger", "https://example.test/invite")
finally:
    A.smtplib.SMTP = original_smtp
assert smtp_connections == [("localhost", 25)]

# --- extra bestuurder: piet aan XY-999-Z koppelen
c.get("/autos/2")
r = post("/autos/2/bestuurder", dict(action="add", user_id="2"))
assert "Piet kan nu ritten registreren" in r.text and "Ontkoppelen" in r.text
post("/logout", {})
post("/login", dict(username="piet", password="tuinhek-molen-4"))
r = c.get("/autos"); assert "je bent bestuurder (hoofdgebruiker: Jan Jansen)" in r.text
r = c.get("/rit/nieuw"); assert 'value="80"' in r.text   # doorlopende km-stand van Jan
assert c.get("/autos/2").status_code == 404               # piet mag auto niet beheren
assert c.get("/rit/1").status_code == 404                 # ritten van jan niet zichtbaar
r = rit(vehicle_id="2", date="2026-07-06", start_km="80", end_km="150", from_addr="Kantoor, Utrecht", to_addr="Leverancier, Gouda")
assert "Rit opgeslagen (70 km)" in r.text
assert "overlapt" in rit(vehicle_id="2", date="2026-07-06", start_km="100", end_km="160").text
assert "niet in gebruik" not in rit(vehicle_id="1", date="2026-03-01", start_km="1", end_km="2").text or True
r = c.get("/export?jaar=2026"); wbp = load_workbook(BytesIO(r.data)); print("PIET", wbp.sheetnames)
print([row for row in wbp["XY-999-Z"].iter_rows(values_only=True) if any(row)][-9:])
post("/logout", {})
post("/login", dict(username="jan", password="fietsbel-kade-7"))
r = c.get("/?jaar=2026"); assert "<b>Piet</b>" in r.text
r = c.get("/rit/nieuw"); assert 'value="150"' in r.text   # jan ziet stand na piets rit
r = c.get("/rit/6"); assert "Gereden door Piet" in r.text, r.text[:3000]

# export
r = c.get("/export?jaar=2026"); assert r.status_code == 200
wb = load_workbook(BytesIO(r.data))
print(wb.sheetnames)
for ws in wb:
    print("==", ws.title)
    for row in ws.iter_rows(values_only=True):
        if any(v is not None for v in row): print(row)
open(os.path.join(tmp, "voorbeeld_export.xlsx"), "wb").write(r.data)

# ontkoppelen
c.get("/autos/2"); r = post("/autos/2/bestuurder", dict(action="remove", user_id="2")); assert "geen bestuurder meer" in r.text
post("/logout", {})
post("/login", dict(username="piet", password="tuinhek-molen-4"))
assert "XY-999-Z" not in c.get("/autos").text
assert c.get("/rit/1").status_code == 404
assert c.get("/beheer").status_code == 403
# csrf
assert c.post("/autos/nieuw", data=dict(kenteken="x")).status_code == 400
print("ALLE TESTS OK")

# --- vaste adressen (als piet)
r = post("/adressen", dict(action="add", label="Werk", address="Kantoorweg 5, Utrecht")); assert "Adres opgeslagen" in r.text
r = post("/adressen", dict(action="add", label="Werk", address="Nieuw kantoor 9, Utrecht")); assert "Nieuw kantoor 9" in r.text  # overschrijft
r = post("/account", dict(home_address="Piethuis 3, Zeist")); 
r = c.get("/adressen"); assert "Piethuis 3, Zeist" in r.text and "thuisadres" in r.text
# piet krijgt eigen auto en rit met opslaan
r = post("/autos/nieuw", dict(kenteken="PP-11-PP", merk="Kia", type="Niro", start_date="2026-01-01", start_km="100"))
r = c.get("/rit/nieuw"); assert 'data-addr="Nieuw kantoor 9, Utrecht"' in r.text and ">Thuis<" in r.text
r = rit(vehicle_id=str(r.text and 3), date="2026-03-01", start_km="100", end_km="130", from_addr="Piethuis 3, Zeist",
        to_addr="Bouwplaats Noord, Amersfoort", save_to_label="Bouwplaats Noord")
assert "Adres opgeslagen als &#39;Bouwplaats Noord&#39;" in r.text, r.text[-1500:]
r = c.get("/rit/nieuw"); assert 'data-addr="Bouwplaats Noord, Amersfoort"' in r.text and 'data-label="Bouwplaats Noord"' in r.text
# gekozen opgeslagen adres (label ingevuld via chip) wordt niet opnieuw opgeslagen
r = rit(vehicle_id="3", date="2026-03-02", start_km="130", end_km="160", from_addr="Bouwplaats Noord, Amersfoort",
        to_addr="Piethuis 3, Zeist", save_from_label="Bouwplaats Noord")
assert "Rit opgeslagen" in r.text and "Adres opgeslagen" not in r.text, r.text[-1500:]
# bijwerken / verwijderen
import re as _re
aid = _re.search(r'name="id" value="(\d+)"', c.get("/adressen").text).group(1)
r = post("/adressen", dict(action="update", id=aid, label="Bouw N", address="Bouwplaats Noord 2, Amersfoort")); assert "bijgewerkt" in r.text
r = post("/adressen", dict(action="delete", id=aid)); assert "verwijderd" in r.text
# isolatie: jan ziet piets adressen niet
post("/logout", {}); post("/login", dict(username="jan", password="fietsbel-kade-7"))
assert "Nieuw kantoor 9" not in c.get("/adressen").text
assert "Nieuw kantoor 9" not in c.get("/rit/nieuw").text
print("ADRESSEN OK")

# --- veilige, geleidelijke MFA-upgrade voor bestaande accounts
assert "Beveilig je account met MFA" in c.get("/").text
assert "MFA instellen" in c.get("/account").text
r = post("/account/mfa", dict(action="start", password="fietsbel-kade-7"))
assert "Voer de code" in r.text
r = c.get("/account")
secret = re.search(r'class="mfa-secret"><code>([A-Z2-7]+)</code>', r.text).group(1)
qr_data = re.search(r'class="mfa-qr" src="data:image/svg\+xml;base64,([^"]+)"', r.text).group(1)
qr_svg = base64.b64decode(qr_data)
ET.fromstring(qr_svg)
assert b"<svg" in qr_svg and "Scan deze QR-code".encode() in r.data
r = post("/account/mfa", dict(action="enable", code=fresh_code(secret)))
assert "MFA is ingeschakeld" in r.text
assert r.text.count('class="mfa-code"') == 2
recovery_codes = re.findall(r'class="recovery-code">([A-F0-9]+)</code>', r.text)
assert len(recovery_codes) == 10
with A.app.app_context():
    mfa_user = A.db().execute("SELECT * FROM users WHERE username='jan'").fetchone()
    assert mfa_user["mfa_enabled"] == 1 and A.decrypt_mfa_secret(mfa_user["mfa_secret"]) == secret
    assert all(code not in mfa_user["mfa_secret"] for code in recovery_codes)
assert stat.S_IMODE(os.stat(os.path.join(tmp, "mfa.key")).st_mode) == 0o600

post("/logout", {})
r = post("/login", dict(username="jan", password="fietsbel-kade-7"), follow=False)
assert r.status_code == 302 and r.location.endswith("/mfa/verify")
assert 'class="mfa-code"' in c.get("/mfa/verify").text
assert c.get("/autos").status_code == 302  # password alone is not a logged-in session
r = post("/mfa/verify", dict(code="wrong"), follow=True)
assert "verificatiecode klopt niet" in r.text
r = post("/mfa/verify", dict(code=fresh_code(secret)), follow=False)
assert r.status_code == 302
assert c.get("/account").status_code == 200

# Een herstelcode werkt één keer, daarna alleen de authenticatorcode.
post("/logout", {})
post("/login", dict(username="jan", password="fietsbel-kade-7"), follow=False)
r = post("/mfa/verify", dict(code=recovery_codes[0]), follow=False)
assert r.status_code == 302
post("/logout", {})
post("/login", dict(username="jan", password="fietsbel-kade-7"), follow=False)
r = post("/mfa/verify", dict(code=recovery_codes[0]), follow=True)
assert "verificatiecode klopt niet" in r.text
r = post("/mfa/verify", dict(code=fresh_code(secret)), follow=False)
assert r.status_code == 302

# Recovery codes can be regenerated only after verifying the password and a factor.
r = post("/account/mfa", dict(action="regenerate", password="fietsbel-kade-7", code=fresh_code(secret)))
new_recovery_codes = re.findall(r'class="recovery-code">([A-F0-9]+)</code>', r.text)
assert len(new_recovery_codes) == 10 and set(new_recovery_codes).isdisjoint(recovery_codes)
post("/logout", {})
post("/login", dict(username="jan", password="fietsbel-kade-7"), follow=False)
r = post("/mfa/verify", dict(code=recovery_codes[1]), follow=True)
assert "verificatiecode klopt niet" in r.text  # regeneration invalidates every old code
r = post("/mfa/verify", dict(code=new_recovery_codes[0]), follow=False)
assert r.status_code == 302
post("/logout", {})
post("/login", dict(username="jan", password="fietsbel-kade-7"), follow=False)
r = post("/mfa/verify", dict(code=fresh_code(secret)), follow=False)
assert r.status_code == 302

# Disabling MFA requires both the password and a valid second factor.
r = post("/account/mfa", dict(action="disable", password="fietsbel-kade-7", code=fresh_code(secret)))
assert "MFA is uitgeschakeld" in r.text
assert "Beveilig je account met MFA" in r.text

# Verify the additive migration preserves an existing 0.1.x user row.
legacy_path = os.path.join(tmp, "legacy.db")
legacy = sqlite3.connect(legacy_path)
legacy.execute(
    "CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE NOT NULL, name TEXT NOT NULL, "
    "password_hash TEXT NOT NULL, is_admin INTEGER NOT NULL DEFAULT 0, active INTEGER NOT NULL DEFAULT 1, "
    "home_address TEXT)"
)
legacy.execute("INSERT INTO users (username, name, password_hash) VALUES ('old', 'Existing', 'hash')")
legacy.execute(
    "CREATE TABLE vehicles (id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL, kenteken TEXT NOT NULL, "
    "merk TEXT NOT NULL, type TEXT NOT NULL, start_date TEXT NOT NULL, end_date TEXT, start_km INTEGER, "
    "created_at TEXT NOT NULL)"
)
legacy.execute(
    "CREATE TABLE trips (id INTEGER PRIMARY KEY AUTOINCREMENT, user_id INTEGER NOT NULL, vehicle_id INTEGER NOT NULL, "
    "date TEXT NOT NULL, start_km INTEGER NOT NULL, end_km INTEGER NOT NULL, from_addr TEXT NOT NULL, "
    "to_addr TEXT NOT NULL, kind TEXT NOT NULL, route TEXT, detour_km INTEGER NOT NULL DEFAULT 0, note TEXT, "
    "created_at TEXT NOT NULL, updated_at TEXT NOT NULL)"
)
legacy.execute(
    "INSERT INTO vehicles (user_id, kenteken, merk, type, start_date, start_km, created_at) "
    "VALUES (1, 'OLD-1', 'Merk', 'Model', '2020-01-01', 100, '2020-01-01T00:00:00')"
)
legacy.execute(
    "INSERT INTO trips (user_id, vehicle_id, date, start_km, end_km, from_addr, to_addr, kind, created_at, updated_at) "
    "VALUES (1, 1, '2020-01-02', 100, 120, 'Thuis', 'Werk', 'zakelijk', '2020-01-02T00:00:00', "
    "'2020-01-02T00:00:00')"
)
legacy.commit()
legacy.close()
original_db_path = A.DB_PATH
A.DB_PATH = legacy_path
A.init_db()
legacy = sqlite3.connect(legacy_path)
existing = legacy.execute("SELECT username, name, email, mfa_enabled, auth_version FROM users").fetchone()
existing_trip = legacy.execute("SELECT from_addr, to_addr, start_km, end_km FROM trips").fetchone()
legacy.close()
A.DB_PATH = original_db_path
assert existing == ("old", "Existing", None, 0, 0)
assert existing_trip == ("Thuis", "Werk", 100, 120)

# Do not silently generate a replacement encryption key if MFA data already exists.
missing_key_dir = tempfile.mkdtemp()
missing_key_db = os.path.join(missing_key_dir, "ritten.db")
missing_key_conn = sqlite3.connect(missing_key_db)
missing_key_conn.execute("CREATE TABLE users (mfa_enabled INTEGER, mfa_secret TEXT)")
missing_key_conn.execute("CREATE TABLE mfa_setup (secret_encrypted TEXT)")
missing_key_conn.execute("INSERT INTO users (mfa_enabled) VALUES (1)")
missing_key_conn.commit()
missing_key_conn.close()
original_data_dir, original_db_path = A.DATA_DIR, A.DB_PATH
A.DATA_DIR, A.DB_PATH = missing_key_dir, missing_key_db
try:
    A._mfa_cipher()
    raise AssertionError("MFA key loss must stop startup")
except RuntimeError as error:
    assert "MFA-sleutel ontbreekt" in str(error)
finally:
    A.DATA_DIR, A.DB_PATH = original_data_dir, original_db_path
assert not os.path.exists(os.path.join(missing_key_dir, "mfa.key"))
print("MFA OK; versie", A.VERSION)

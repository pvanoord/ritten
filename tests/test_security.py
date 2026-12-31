"""Beveiligingstests: python3 tests/test_security.py"""
import io, os, re, stat, sys, tempfile, time
tmp = tempfile.mkdtemp()
# Bestanden zoals een oudere versie ze achterliet: leesbaar voor iedereen.
with open(os.path.join(tmp, "secret.key"), "w") as f:
    f.write("a" * 64)
os.chmod(os.path.join(tmp, "secret.key"), 0o664)
os.environ["DATA_DIR"] = tmp
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app as A
import pyotp
from openpyxl import load_workbook

log = io.StringIO()
A.seclog.handlers[0].setStream(log)
PW, T = "fietsbel-kade-7", "2026-01-01T00:00:00"

def sql(query, *args):
    with A.app.app_context():
        rows = A.db().execute(query, args).fetchall(); A.db().commit()
        return rows

H = A.generate_password_hash(PW)
for name, admin in (("admin", 1), ("jan", 0), ("piet", 0), ("eva", 0)):
    sql("INSERT INTO users (username, name, password_hash, is_admin) VALUES (?,?,?,?)", name, name.title(), H, admin)
for uid in (2, 3):
    sql("INSERT INTO vehicles (user_id, kenteken, merk, type, start_date, created_at) VALUES (?,?,'M','T','2026-01-01',?)",
        uid, f"K/{uid}:[x]", T)

def post(c, url, data, ip="10.0.0.1", **kw):
    c.get("/login"); c.get("/account")
    with c.session_transaction() as s:
        data = {"csrf": s.get("csrf"), **data}
    return c.post(url, data=data, headers={"X-Forwarded-For": ip}, **kw)

def login(user, pw=PW, ip="10.0.0.1", c=None, **kw):
    c = c or A.app.test_client()
    return c, post(c, "/login", dict(username=user, password=pw), ip, **kw)

def flash(r):
    return re.findall(r'class="flash error">([^<]*)', r.text)

# bestandsrechten, ook van bestaande bestanden
for name in ("secret.key", "ritten.db", "mfa.key"):
    assert stat.S_IMODE(os.stat(os.path.join(tmp, name)).st_mode) == 0o600, name

# inlogbeperking: per gebruiker+adres; andere gebruikers en adressen blijven werken
for i in range(10):
    assert login("jan", f"fout{i}")[1].status_code == 200
assert login("jan")[1].status_code == 429
assert login("jan", ip="10.0.0.2")[1].status_code == 302 and login("piet")[1].status_code == 302
assert login("jan")[1].status_code == 429  # het eerste adres blijft geblokkeerd
sql("UPDATE login_limits SET expires_at=?", time.time() - 1)
assert login("jan")[1].status_code == 302
# verspreid over veel adressen, en één adres met veel namen (IPv6 telt per /64)
for i in range(50):
    login("eva", "fout", ip=f"10.1.0.{i}")
assert login("eva", ip="10.9.9.9")[1].status_code == 429
for i in range(50):
    login(f"naam{i}", "fout", ip=f"2001:db8::{i + 1}")
assert login("piet", ip="2001:db8::ffff")[1].status_code == 429 and login("piet", ip="2001:db8:1::1")[1].status_code == 302
# nieuw wachtwoord door de beheerder heft de blokkade van die gebruiker op
adm, r = login("admin", ip="10.0.0.3")
post(adm, "/beheer", dict(action="reset", uid=4, password="appel-peer-kers"))
eva, r = login("eva", "appel-peer-kers", ip="10.1.0.5"); assert r.status_code == 302

# onbekende gebruiker kost evenveel rekenwerk
def median(user):
    t = []
    for i in range(7):
        c = A.app.test_client(); c.get("/login")
        with c.session_transaction() as s: token = s["csrf"]
        a = time.perf_counter()
        c.post("/login", data=dict(csrf=token, username=user, password="x"), headers={"X-Forwarded-For": f"10.5.{i}.1"})
        t.append(time.perf_counter() - a)
    return sorted(t)[3]
assert median("bestaatniet") > median("piet") / 3

# doorsturen na inloggen
for bad in ("//evil.test", "/\\evil.test", "/\t/evil.test", "/\n/evil.test", "/\r/evil.test", " //evil.test",
            "https://evil.test", "javascript:alert(1)", ""):
    c = A.app.test_client(); c.get("/login")
    with c.session_transaction() as s: token = s["csrf"]
    r = c.post("/login", query_string={"next": bad}, data=dict(csrf=token, username="piet", password=PW))
    assert r.status_code == 302 and r.location == "/", (bad, r.status_code, r.location)
with A.app.test_request_context():
    assert A.safe_next("/rit/3") == "/rit/3" and A.safe_next("/?jaar=2026&pagina=2") == "/?jaar=2026&pagina=2"

# uitloggen trekt alleen deze sessie in; cookies van vóór 1.0.2 werken niet meer
one, _ = login("piet"); two, _ = login("piet")
stolen = one.get_cookie("session").value
post(one, "/logout", {})
thief = A.app.test_client(); thief.set_cookie("session", stolen)
assert thief.get("/account").status_code == 302 and two.get("/account").status_code == 200
old = A.app.test_client()
with old.session_transaction() as s: s["uid"] = 3; s["auth_version"] = 0
assert old.get("/account").status_code == 302

# een MFA-code werkt één keer
secret = pyotp.random_base32()
with A.app.app_context(): enc = A.encrypt_mfa_secret(secret)
sql("UPDATE users SET mfa_enabled=1, mfa_secret=? WHERE id=4", enc)
code, seen = pyotp.TOTP(secret).now(), []
for _ in range(2):
    c, _r = login("eva", "appel-peer-kers", ip="10.0.0.4"); post(c, "/mfa/verify", dict(code=code)); seen.append(c.get("/account").status_code)
assert seen == [200, 302], seen

# klokverschil: uitleg bij het instellen, maar de code wordt niet geaccepteerd; bij het inloggen alleen in de log
c, _r = login("piet", ip="10.0.0.5")
post(c, "/account/mfa", dict(action="start", password=PW))
with A.app.app_context(): setup = A.decrypt_mfa_secret(sql("SELECT secret_encrypted FROM mfa_setup WHERE user_id=3")[0][0])
for shift in (-90, 90):
    r = post(c, "/account/mfa", dict(action="enable", code=pyotp.TOTP(setup).at(time.time() + shift)), follow_redirects=True)
    assert "seconden uiteen" in flash(r)[0] and sql("SELECT mfa_enabled FROM users WHERE id=3")[0][0] == 0
r = post(c, "/account/mfa", dict(action="enable", code=pyotp.TOTP(setup).at(time.time() - 3600)), follow_redirects=True)
assert "Probeer het opnieuw" in flash(r)[0]
post(c, "/account/mfa", dict(action="cancel"))
c, _r = login("eva", "appel-peer-kers", ip="10.0.0.4")
r = post(c, "/mfa/verify", dict(code=pyotp.TOTP(secret).at(time.time() + 90)))
assert "uiteen" not in r.text and c.get("/account").status_code == 302
assert re.search(r'"klokverschil_seconden": (60|90|120)', log.getvalue())

# wachtwoordbeleid
for bad in ("kort", "password12", "Welkom2026!", "1234567890", "aaaaaaaaaaaa", "jan1234567", "Geheim-12345"):
    assert A.password_error(bad, "jan"), bad
for ok in (PW, "correct paard batterij", "Xk7!pQ2#vL9z"):
    assert A.password_error(ok, "jan") is None, ok
n = sql("SELECT COUNT(*) FROM users")[0][0]
post(adm, "/beheer", dict(action="create", name="Z", username="zwak", password="password12"))
assert sql("SELECT COUNT(*) FROM users")[0][0] == n

# export: formules blijven tekst, oude stuurtekens en bijzondere kentekens breken niets
piet, _ = login("piet")
def trip(**kw):
    d = dict(vehicle_id=2, date="2026-02-02", kind="zakelijk", start_km=20, end_km=30, from_addr="A", to_addr="B"); d.update(kw)
    return post(piet, "/rit/nieuw", d)
evil = '=HYPERLINK("https://evil.test","klik")'
assert trip(from_addr=evil, note="=1+1").status_code == 302
sql("UPDATE trips SET to_addr=? WHERE user_id=3", "B\x07eton")
post(piet, "/rit/1", dict(vehicle_id=2, date="2026-02-02", kind="zakelijk", start_km=20, end_km=31, from_addr=evil, to_addr="C"))
r = piet.get("/export?jaar=2026"); assert r.status_code == 200
cells = [c for ws in load_workbook(io.BytesIO(r.data)) for row in ws for c in row if c.value is not None]
assert not [c for c in cells if c.data_type == "f"] and any(c.value == evil and c.quotePrefix for c in cells)
assert any("Beton" in str(c.value) for c in cells)

# ongeldige invoer geeft nooit een serverfout
A.app.config["PROPAGATE_EXCEPTIONS"] = False
B = "9" * 30
for u in ("/export?jaar=99999", f"/export?jaar={B}", f"/rit/{B}", f"/autos/{B}", f"/rit/nieuw?retour={B}", "/export?jaar=-5"):
    assert piet.get(u).status_code in (400, 404), u
car = dict(kenteken="A", merk="A", type="A", start_date="2026-01-01")
for u, d in (("/adressen", dict(action="delete", id=B)), ("/account", dict(csrf="é")),
             ("/adressen", dict(action="add", label="x", address="A" * 3000)), ("/adressen", dict(action="add", label="x", address="A" * 300000))):
    assert post(piet, u, d).status_code in (400, 413), u
assert trip(to_addr="b\x00").status_code == 400
assert "te groot" in flash(trip(start_km=40, end_km=B))[0]
assert "te groot" in flash(post(piet, "/autos/nieuw", {**car, "start_km": B}))[0]
assert "Ongeldige datum" in flash(post(piet, "/autos/nieuw", {**car, "start_date": "0001-01-01", "close_previous": 1}))[0]
assert post(adm, "/autos/1", {**car, "owner_id": "x"}).status_code == 400
assert post(adm, "/beheer", dict(action="toggle", uid=999)).status_code == 404

# headers; geen inline handlers of scripts zonder nonce
post(piet, "/adressen", dict(action="add", label="Foto's", address="z"))
for c, u in ((piet, "/"), (piet, "/rit/nieuw"), (piet, "/rit/1"), (piet, "/adressen"), (piet, "/autos/2"), (piet, "/account"),
             (adm, "/beheer"), (A.app.test_client(), "/login"), (piet, "/bestaat-niet")):
    r = c.get(u); csp = r.headers["Content-Security-Policy"]; nonce = re.search(r"'nonce-([^']+)'", csp).group(1)
    scripts = re.findall(r"<script([^>]*)>", r.text)
    assert scripts and all(s == f' nonce="{nonce}"' for s in scripts), u
    assert not re.search(r"<[^>]+\son[a-z]+=", r.text), u
    assert r.headers["X-Frame-Options"] == "DENY" and r.headers["Cache-Control"] == "no-store"
assert piet.get("/").headers["Content-Security-Policy"] != piet.get("/").headers["Content-Security-Policy"]
assert "no-store" not in piet.get("/static/style.css").headers.get("Cache-Control", "")
assert 'data-confirm="Foto&#39;s verwijderen?"' in piet.get("/adressen").text

# toegang tot gegevens van anderen
before = [tuple(r) for r in sql("SELECT * FROM trips")]
jan, _ = login("jan", ip="10.0.0.7")
assert jan.get("/rit/1").status_code == 404 and jan.get("/autos/2").status_code == 404 and jan.get("/beheer").status_code == 403
assert post(jan, "/rit/1/verwijderen", {}).status_code == 404 and post(jan, "/beheer", dict(action="toggle", uid=3)).status_code == 403
assert before == [tuple(r) for r in sql("SELECT * FROM trips")]

# log: gebeurtenissen aanwezig, geen wachtwoorden, geen vervalste regels
login("x\nBEVEILIGING login_gelukt", "mijn-geheime-invoer", ip="10.0.0.8")
text = log.getvalue()
for event in ("login_gelukt", "login_mislukt", "login_geblokkeerd", "mfa_code_onjuist", "uitgelogd", "wachtwoord_gereset"):
    assert f"BEVEILIGING {event} " in text, event
assert PW not in text and "appel-peer-kers" not in text and "mijn-geheime-invoer" not in text
assert all(re.match(r"\d{4}-\d\d-\d\d .* BEVEILIGING \w+ \{.*\}$", line) for line in text.splitlines())
print("BEVEILIGING OK; versie", A.VERSION)

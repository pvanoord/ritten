"""Bladeren en zoeken in de rittenlijst: python3 tests/test_search.py"""
import os, re, sys, tempfile
os.environ["DATA_DIR"] = tempfile.mkdtemp()
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app as A
from datetime import date, timedelta

T = "2026-01-01T00:00:00"
with A.app.app_context():
    d = A.db()
    for n in ("jan", "piet"):
        d.execute("INSERT INTO users (username, name, password_hash) VALUES (?,?,?)",
                  (n, n.title(), A.generate_password_hash("geheim123")))
    for uid in (1, 2):
        d.execute("INSERT INTO vehicles (user_id, kenteken, merk, type, start_date, created_at) "
                  "VALUES (?,?,'Merk','Type','2024-01-01',?)", (uid, f"AUTO-{uid}", T))
    def trip(uid, day, km, to, kind="zakelijk", detour=0):
        d.execute("INSERT INTO trips (user_id, vehicle_id, date, start_km, end_km, from_addr, to_addr, kind, detour_km, "
                  "created_at, updated_at) VALUES (?,?,?,?,?,'Thuis 1, Utrecht',?,?,?,?,?)",
                  (uid, uid, day, km, km + 10, to, kind, detour, T, T))
    for i in range(45):
        trip(1, (date(2026, 1, 1) + timedelta(days=i)).isoformat(), 1000 + i * 10, f"Bestemming {i:02d}.")
    trip(1, "2025-03-01", 500, "Dam 4, 1012NP Amsterdam")
    trip(1, "2026-03-01", 2000, "Dam 4, 1012 NP Amsterdam", "prive", 3)
    trip(1, "2026-04-01", 2010, "Café Één, 100%_straat 5, Breda")
    trip(2, "2026-03-02", 100, "Dam 4, 1012NP Amsterdam Geheim")
    d.execute("INSERT INTO addresses (user_id, label, address) VALUES (1,'Klant Jansen','Bestemming 07.')")
    d.execute("INSERT INTO addresses (user_id, label, address) VALUES (2,'Geheimklant','Bestemming 08.')")
    d.commit()

c = A.app.test_client()

def post(url, data):
    c.get("/login")
    with c.session_transaction() as s:
        data = {**data, "csrf": s["csrf"]}
    return c.post(url, data=data, follow_redirects=True)

def rows(r):
    assert r.status_code == 200, r.status_code
    return re.findall(r'class="addr">Thuis 1, Utrecht → (.*?)</div>', r.text)

def find(**args):
    return c.get("/", query_string=args)

post("/login", dict(username="jan", password="geheim123"))

# bladeren: 47 ritten in 2026, standaard 20 per pagina, elke rit precies één keer
p = [rows(find(jaar="2026", pagina=n)) for n in (1, 2, 3)]
assert [len(x) for x in p] == [20, 20, 7] and len(set(sum(p, []))) == 47
r = find(jaar="2026"); assert "Pagina 1 van 3" in r.text and "Ouder" in r.text and "Nieuwer" not in r.text
r = find(jaar="2026", pagina=3); assert "Nieuwer" in r.text and "Ouder" not in r.text
for bad, shown in (("99", 3), ("0", 1), ("-5", 1), ("x", 1), ("9" * 30, 3)):
    assert f"Pagina {shown} van 3" in find(jaar="2026", pagina=bad).text, bad
# totalen gelden voor het hele jaar, op elke pagina
for n in (1, 3):
    t = find(jaar="2026", pagina=n).text
    assert "<b>460</b>" in t and "<b>13 / 500</b>" in t and "47 ritten in 2026" in t

# instelling per gebruiker
assert 'name="trips_per_page" value="20"' in c.get("/account").text
assert "Opgeslagen" in post("/account", dict(home_address="Thuis 1, Utrecht", trips_per_page="50")).text
assert len(rows(find(jaar="2026"))) == 47 and "Pagina 1" not in find(jaar="2026").text
for bad in ("4", "201", "abc", ""):
    assert 'class="flash error"' in post("/account", dict(home_address="Weg", trips_per_page=bad)).text
with A.app.app_context():
    assert [tuple(x) for x in A.db().execute("SELECT trips_per_page, home_address FROM users ORDER BY id")] == \
        [(50, "Thuis 1, Utrecht"), (20, None)]
post("/account", dict(home_address="", trips_per_page="20"))

# zoeken: alle jaren, woordvolgorde, hoofdletters, postcode met/zonder spatie; nooit ritten van een ander
for q in ("dam amsterdam", "AMSTERDAM dam", "1012 np", "1012NP", "Dam 4, Amsterdam"):
    r = find(q=q); assert len(rows(r)) == 2 and "Geheim" not in r.text and "AUTO-2" not in r.text, q
assert "2 ritten gevonden · 20 km" in r.text
assert len(rows(find(q="cafe een"))) == 1
assert len(rows(find(q="100%_"))) == 1 and rows(find(q="%")) == ["Café Één, 100%_straat 5, Breda"]
assert rows(find(q="klant jansen")) == ["Bestemming 07."] and rows(find(q="geheimklant")) == []
assert "Geen ritten gevonden" in find(q="bestaat niet").text
assert "48 ritten gevonden" in find(q="utrecht").text  # vertrekadres telt ook mee

# periode, inclusief begin- en einddatum
assert rows(find(q="dam", van="2026-01-01", tot="2026-12-31")) == ["Dam 4, 1012 NP Amsterdam"]
assert len(rows(find(van="2026-01-03", tot="2026-01-05"))) == 3
assert len(rows(find(q="dam", tot="2025-03-01"))) == 1 and len(rows(find(van="2026-04-01"))) == 1
r = find(van="2026-05-01", tot="2026-01-01"); assert "begindatum ligt na" in r.text and not rows(r)
assert "Ongeldige datum" in find(van="fout").text
# zoekopdracht blijft staan bij bladeren en wordt veilig getoond
r = find(q="utrecht", van="2026-01-01")
nxt = re.search(r'rel="next" href="([^"]+)"', r.text).group(1).replace("&amp;", "&")
r = c.get(nxt); assert "Pagina 2 van 3" in r.text and 'value="utrecht"' in r.text and 'value="2026-01-01"' in r.text
assert "<script>x" not in find(q='"><script>x').text
# zoektermen horen niet in het toegangslog
import runpy
fmt = runpy.run_path(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "gunicorn.conf.py"))["access_log_format"]
assert "%(U)s" in fmt and not any(x in fmt for x in ("%(r)s", "%(q)s", "%(f)s", "{"))
print("ZOEKEN EN BLADEREN OK; versie", A.VERSION)

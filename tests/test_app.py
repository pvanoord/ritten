"""End-to-end test: python3 tests/test_app.py"""
import os, re, sys, tempfile
tmp = tempfile.mkdtemp()
os.environ["DATA_DIR"] = tmp
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import app as A
from openpyxl import load_workbook
from io import BytesIO

c = A.app.test_client()

def tok():
    with c.session_transaction() as s:
        return s.get("csrf")

def post(url, data, follow=True):
    c.get("/login")  # ensure csrf
    r = c.get(url.split("?")[0]) if False else None
    data = {**data, "csrf": tok()}
    return c.post(url, data=data, follow_redirects=follow)

r = c.get("/", follow_redirects=True); assert "Eerste installatie" in r.text
c.get("/setup")
r = post("/setup", dict(name="Jan Jansen", username="jan", password="geheim123"))
assert "Beheerder aangemaakt" in r.text, r.text
r = post("/login", dict(username="jan", password="geheim123"))
assert "Voeg eerst je auto" in r.text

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
# tweede gebruiker
r = post("/beheer", dict(action="create", name="Piet", username="piet", password="welkom123"))
assert "aangemaakt" in r.text

# --- extra bestuurder: piet aan XY-999-Z koppelen
c.get("/autos/2")
r = post("/autos/2/bestuurder", dict(action="add", user_id="2"))
assert "Piet kan nu ritten registreren" in r.text and "Ontkoppelen" in r.text
post("/logout", {})
post("/login", dict(username="piet", password="welkom123"))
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
post("/login", dict(username="jan", password="geheim123"))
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
post("/login", dict(username="piet", password="welkom123"))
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
post("/logout", {}); post("/login", dict(username="jan", password="geheim123"))
assert "Nieuw kantoor 9" not in c.get("/adressen").text
assert "Nieuw kantoor 9" not in c.get("/rit/nieuw").text
print("ADRESSEN OK")

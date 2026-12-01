# Ritten – zelf gehoste kilometerregistratie

> **Versie 0.1.1-dev – development release.** Werkt, maar is nog in ontwikkeling. Zie [CHANGELOG.md](CHANGELOG.md).

Kleine webapp om ritten vanaf je telefoon bij te houden volgens de eisen van de Belastingdienst
voor een sluitende rittenregistratie (auto van de zaak / lease, < 500 km privé).

## Wat het vastlegt

**Per auto:** merk, type, kenteken en periode van terbeschikkingstelling (van – tot).
Wissel je van auto in het jaar, dan voeg je de nieuwe auto toe; de vorige wordt afgesloten op de dag ervoor.

**Per rit:** datum, begin- en eindstand, vertrek- en aankomstadres, soort rit (zakelijk / woon-werk / privé),
afwijkende route (indien niet de gebruikelijke), privé-omrijkilometers en een toelichting.

**Controles:** eindstand > beginstand, rit valt binnen gebruiksperiode van de auto, geen overlappende
kilometerstanden, en een waarschuwing als er kilometers tussen twee ritten ontbreken.
Elke wijziging of verwijdering wordt vastgelegd in een historie (ook in de export).

**Excel-export** (per jaar, op elk moment): tabblad *Overzicht* met totalen per auto en privé-totaal t.o.v.
500 km, een tabblad per kenteken met alle ritten, *Controle* (niet-aansluitende standen) en *Wijzigingen*.

**Gebruikers:** de eerste gebruiker wordt beheerder; die maakt andere gebruikers aan. De beheerder kan per
gebruiker een export maken en alle auto's beheren.

**Vaste adressen:** onder *Adressen* sla je adressen op met een naam (Werk, Klant Jansen). Bij een rit kies je
ze met één tik, of je tikt bij het adres op "☆ Dit adres opslaan". Het thuisadres uit *Account* staat er
automatisch bij. Adressen zijn per gebruiker.

**Extra bestuurders:** elke auto heeft een hoofdgebruiker (aan wie hij ter beschikking staat). Op de pagina
van de auto koppel je andere gebruikers als bestuurder. Zij kunnen dan ritten met die auto registreren; de
kilometerstand loopt gewoon door. De hoofdgebruiker ziet (en kan corrigeren) alle ritten op zijn auto, met de
naam van de bestuurder, en die staan ook in zijn export. Een bestuurder ziet alleen zijn eigen ritten.
Ontkoppelen kan altijd; eerdere ritten blijven bewaard.

## Installatie (Docker)

```bash
git clone <jouw-repo> ritten   # of kopieer de map naar de server
cd ritten
mkdir -p data && sudo chown 1000:1000 data
docker compose up -d --build
```

De app draait op `127.0.0.1:8000`. Zet er een reverse proxy met HTTPS voor, bijvoorbeeld Caddy:

```
ritten.jouwdomein.nl {
    reverse_proxy 127.0.0.1:8000
}
```

Open daarna `https://ritten.jouwdomein.nl`, maak het beheerdersaccount aan en voeg je auto toe.

**Op je telefoon:** open de site en kies *Zet op beginscherm* (iPhone: deelknop; Android: menu ⋮).
Hij opent dan als een app.

Wil je eerst zonder HTTPS testen, zet dan `SECURE_COOKIES=0` in `docker-compose.yml` en
`ports: "8000:8000"` – anders kun je niet inloggen via http.

## Zonder Docker

```bash
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt
DATA_DIR=/var/lib/ritten gunicorn -b 127.0.0.1:8000 --preload app:app
```

## Back-up

Alle gegevens staan in `data/ritten.db` (SQLite). De Belastingdienst kan tot 7 jaar terug gegevens opvragen,
dus maak regelmatig een back-up, bijvoorbeeld dagelijks via cron:

```bash
sqlite3 /pad/naar/ritten/data/ritten.db ".backup '/backup/ritten-$(date +\%F).db'"
```

Bewaar daarnaast per jaar de Excel-export.

## Updaten

```bash
docker compose up -d --build
```

## Testen

```bash
pip install -r requirements.txt
python3 tests/test_app.py
```

## Let op

Deze app is geen RRS-gecertificeerd systeem. Een handmatige registratie is toegestaan, maar de
bewijslast ligt bij jou: vul ritten direct na afloop in en zorg dat de kilometerstanden aansluiten.
Bewaar ondersteunend bewijs (tankbonnen, agenda, onderhoudsnota's met kilometerstand).

# Ritten – zelf gehoste kilometerregistratie

> **Versie 1.1-dev.** In ontwikkeling; de stabiele versie staat op de branch `main`. Zie [CHANGELOG.md](CHANGELOG.md).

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

**Gebruikers beheren:** maak in *Beheer* direct een gebruiker aan met naam, gebruikersnaam en wachtwoord
(minimaal 10 tekens). Het account is meteen actief. E-mailinstellingen zijn alleen nog nodig om eerder verstuurde,
openstaande uitnodigingen opnieuw te versturen. Daarvoor is een afzenderadres vereist; de SMTP-server is optioneel
en valt dan terug op `localhost:25` zonder versleuteling. In Docker is `localhost` de container zelf, waar een lokale
SMTP-relay bereikbaar moet zijn. Een SMTP-server kan ook expliciet worden ingevuld met STARTTLS, SSL/TLS of een
lokale relay zonder authenticatie. SMTP-wachtwoorden worden versleuteld opgeslagen.

**Vaste adressen:** onder *Adressen* sla je adressen op met een naam (Werk, Klant Jansen). Bij een rit kies je
ze met één tik, of je tikt bij het adres op "☆ Dit adres opslaan". Het thuisadres uit *Account* staat er
automatisch bij. Adressen zijn per gebruiker.

**Zoeken en bladeren:** de rittenlijst toont standaard 20 ritten per pagina; dat aantal pas je aan onder *Account*.
Met *Ritten zoeken* vind je alle ritten van of naar een adres, eventueel binnen een periode. Hoofdletters, accenten en
de volgorde van de woorden maken niet uit. Zonder datums wordt in alle jaren gezocht.

**GPS-locatie:** bij het aankomstadres vult *Gebruik GPS-locatie* het dichtstbijzijnde Nederlandse adres in (bij
benadering, binnen 200 meter; controleer het huisnummer). De browser stuurt de coördinaten daarvoor naar de
[PDOK Locatieserver](https://www.pdok.nl). Wordt er geen adres gevonden, dan worden de coördinaten ingevuld.
GPS werkt alleen via HTTPS.

**Extra bestuurders:** elke auto heeft een hoofdgebruiker (aan wie hij ter beschikking staat). Op de pagina
van de auto koppel je andere gebruikers als bestuurder. Zij kunnen dan ritten met die auto registreren; de
kilometerstand loopt gewoon door. De hoofdgebruiker ziet (en kan corrigeren) alle ritten op zijn auto, met de
naam van de bestuurder, en die staan ook in zijn export. Een bestuurder ziet alleen zijn eigen ritten.
Ontkoppelen kan altijd; eerdere ritten blijven bewaard.

**MFA:** gebruikers kunnen onder *Account* optioneel tweestapsverificatie instellen met een TOTP-authenticator-app door de QR-code te scannen of de sleutel handmatig in te voeren.
Zodra ingeschakeld is een code vereist bij elke nieuwe login. Er worden eenmalige herstelcodes getoond; bewaar
deze veilig. De app bewaart de TOTP-sleutel versleuteld in `data/ritten.db` en de encryptiesleutel in
`data/mfa.key`. Maak van beide bestanden samen een back-up. Bestaande gebruikers krijgen na het inloggen een
herinnering om MFA in te stellen; accounts blijven toegankelijk zonder MFA totdat de gebruiker dit activeert.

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
    header Strict-Transport-Security "max-age=31536000"
    reverse_proxy 127.0.0.1:8000
}
```

De proxy moet het IP-adres van de bezoeker doorgeven in `X-Forwarded-For` (Caddy doet dat vanzelf; bij nginx met
`proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;`). De inlogbeveiliging telt mislukte pogingen per
IP-adres. Maak de app nooit rechtstreeks, zonder proxy, bereikbaar vanaf internet.

Maak het beheerdersaccount direct na de installatie aan: tot die tijd kan iedereen die de site opent dat doen.

Open daarna `https://ritten.jouwdomein.nl`, maak het beheerdersaccount aan en voeg je auto toe.

**Op je telefoon:** open de site en kies *Zet op beginscherm* (iPhone: deelknop; Android: menu ⋮).
Hij opent dan als een app.

Wil je eerst zonder HTTPS testen, zet dan `SECURE_COOKIES=0` in `docker-compose.yml` en
`ports: "8000:8000"` – anders kun je niet inloggen via http.

## Zonder Docker

```bash
python3 -m venv venv && . venv/bin/activate
pip install -r requirements.txt
DATA_DIR=/var/lib/ritten gunicorn -b 127.0.0.1:8000 --threads 4 --preload app:app
```

## Beveiliging

- **Inloggen:** na 10 mislukte pogingen voor een gebruiker vanaf hetzelfde adres (of 50 per gebruiker of per adres in
  totaal) is inloggen een kwartier geblokkeerd. Stelt de beheerder een nieuw wachtwoord in, dan vervalt de blokkade van
  die gebruiker.
- **Log:** logins, MFA-wijzigingen en beheeracties staan met gebruikersnaam en IP-adres in de log. Bekijk ze met
  `docker compose logs | grep BEVEILIGING`.
- **Toegangslog:** het log van de app bevat geen zoektermen (`gunicorn.conf.py`). Je proxy kan de volledige URL, en dus
  gezochte adressen, wel zelf vastleggen.
- **Klok:** MFA-codes hangen af van de tijd. Zorg dat de klok van de server automatisch gelijk loopt (`timedatectl` toont
  dan `System clock synchronized: yes`).
- **Bestanden:** de database en sleutels in `data/` zijn alleen leesbaar voor het account waaronder de app draait. Maak
  back-ups met dat account of als root.

## Back-up

Alle gegevens staan in `data/ritten.db` (SQLite). Als MFA is ingeschakeld of SMTP-authenticatie is ingesteld,
is ook `data/mfa.key` nodig om de versleutelde MFA- en SMTP-sleutels te lezen. Back-up daarom de volledige
`data/`-map; herstel de database en de sleutel altijd samen. Zonder `mfa.key` kunnen accounts met MFA niet
inloggen en SMTP-wachtwoorden niet worden ontsleuteld. De Belastingdienst kan tot
7 jaar terug gegevens opvragen, dus maak regelmatig een back-up, bijvoorbeeld dagelijks via cron:

```bash
sqlite3 /pad/naar/ritten/data/ritten.db ".backup '/backup/ritten-$(date +\%F).db'"
```

Bewaar daarnaast per jaar de Excel-export.

## Updaten

Maak vóór een productie-update eerst een back-up van de volledige `data/`-map. Kom je van een
versie vóór 0.2, dan voegt de eerste start MFA-, e-mail- en uitnodigingstabellen toe aan de bestaande SQLite-database; bestaande accounts, auto's en ritten
blijven behouden. Zorg dat het proces de `data/`-map kan beschrijven. Gebruikers zonder MFA blijven inloggen
met hun huidige wachtwoord en krijgen daarna een herinnering om MFA in te stellen.

```bash
docker compose up -d --build
```

## Testen

```bash
pip install -r requirements.txt
python3 tests/test_app.py
python3 tests/test_search.py
python3 tests/test_security.py
```

## Let op

Deze app is geen RRS-gecertificeerd systeem. Een handmatige registratie is toegestaan, maar de
bewijslast ligt bij jou: vul ritten direct na afloop in en zorg dat de kilometerstanden aansluiten.
Bewaar ondersteunend bewijs (tankbonnen, agenda, onderhoudsnota's met kilometerstand).

## Licentie

Ritten is gratis voor iedereen te gebruiken, aan te passen en te verspreiden, ook zakelijk, onder de
[MIT-licentie](LICENSE). Laat de licentietekst en de naam van de maker erbij staan. De app wordt geleverd
zonder garantie.

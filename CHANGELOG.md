# Changelog

## 1.1 – in ontwikkeling

- Rittenlijst verdeeld over pagina's: standaard 20 ritten per pagina, per gebruiker in te stellen onder Account (5 t/m 200)
- Ritten zoeken op vertrek- of aankomstadres of op de naam van een opgeslagen adres, met een periode (van / tot en met)
- Zoektermen en datums komen niet in het toegangslog van de app
- Bestaande databases krijgen automatisch een extra kolom voor het aantal ritten per pagina

## 1.0.2 – 2026-12-31

Beveiligingsupdate, na een controle op basis van de OWASP Top 10 (2025). Updaten wordt aangeraden. Na de update moet iedereen één keer opnieuw inloggen.

- Inloggen wordt na te veel mislukte pogingen een kwartier geblokkeerd; de antwoordtijd verraadt niet meer of een gebruikersnaam bestaat
- Uitloggen trekt de sessie ook op de server in
- Een MFA-code werkt nog maar één keer
- Bij het instellen van MFA meldt de app het als de klok van de server en je telefoon niet gelijk lopen
- De app verwerkt meer verbindingen tegelijk, zodat stille browserverbindingen hem niet meer ophouden
- Nieuwe wachtwoorden zijn minimaal 10 tekens en mogen niet makkelijk te raden zijn; bestaande wachtwoorden blijven werken
- Na het inloggen kun je niet meer naar een andere website worden doorgestuurd
- Excel-export: invoer die met "=" begint blijft tekst; stuurtekens en bijzondere tekens in een kenteken blokkeren de export niet meer
- Bevestigingsvraag bij verwijderen en ontkoppelen werkt ook bij namen met een apostrof
- Beveiligingsheaders toegevoegd, waaronder een Content Security Policy
- Beveiligingslog van logins, MFA-wijzigingen en beheeracties (`docker compose logs`)
- Database en sleutelbestanden zijn alleen nog leesbaar voor het account waaronder de app draait
- Ongeldige getallen, datums en te lange invoer geven een nette melding in plaats van een serverfout
- `cryptography` bijgewerkt naar versie 50 of nieuwer; `python app.py` start niet meer in debugmodus

## 1.0.1 – 2026-12-31

- MIT-licentie toegevoegd: gratis te gebruiken, aan te passen en te verspreiden

## 1.0 – 2026-12-30

Eerste stabiele versie.

- GPS-locatie zoekt het dichtstbijzijnde adres (straat, huisnummer, postcode en plaats) op via PDOK; de coördinaten worden daarvoor naar PDOK gestuurd. Zonder resultaat blijven de coördinaten staan
- De melding dat GPS niet beschikbaar is, wordt nu ook echt getoond

## 0.2.2 – 2026-12-21

- Navigatiemenu sluit bij tikken ernaast, bij kiezen van een menu-item, met Escape en na terugvegen
- Menuknop en uitklapmenu uitgelijnd met de rest van de pagina

## 0.2.1 – 2026-12-21

- Vormgeving in Apple-stijl: iOS-vormen en -lettertype, doorschijnende kopbalk, grote titels, kaarten zonder randen; de groene huiskleur blijft de accentkleur
- Soort rit als segmentknop, vinkjes als schakelaars, soort rit als gekleurd label in de rittenlijst
- Navigatiemenu als iOS-uitklapmenu
- Kleur van de statusbalk volgt het gekozen thema
- Het veld "Dit adres opslaan" verschijnt weer pas na tikken op de link

## 0.2 – 2026-12-05

- Optionele MFA met authenticator-app (TOTP), eenmalige herstelcodes en herinnering voor accounts die MFA nog niet hebben ingesteld
- Bestaande databases worden automatisch uitgebreid zonder bestaande gebruikers- of ritgegevens te verwijderen
- Nieuwe gebruikers direct aanmaken met gebruikersnaam en wachtwoord; bestaande openstaande e-mailuitnodigingen blijven ondersteund
- SMTP-server voor uitnodigingen is optioneel; leeg gebruikt localhost:25
- Wachtwoordvelden zijn maximaal 25 tekens breed

## 0.1.2 – 2026-12-01

- Keuzemenu voor de auto en datumvelden zijn niet breder dan hun inhoud
- Vertrek- en aankomstadres mogen niet hetzelfde zijn (controle in formulier en op de server)

## 0.1.1 – 2026-12-01

- Licht thema is nu standaard; op de Account-pagina kies je per apparaat Licht, Donker of Automatisch (volgt systeem)
- Bij het kiezen van een opgeslagen adres wordt de naam ook in het veld "Dit adres opslaan" ingevuld
- Een gekozen opgeslagen adres wordt bij het opslaan van de rit niet opnieuw opgeslagen

## 0.1.0-dev – 2026-11-30

Eerste development release. Nog niet geschikt voor productiegebruik zonder eigen controle.

- Ritten registreren vanaf de telefoon (PWA), met alle velden die de Belastingdienst eist
- Auto's met periode van terbeschikkingstelling; wisselen van auto binnen het kalenderjaar
- Meerdere gebruikers, beheerdersrol
- Extra bestuurders koppelen aan een auto
- Vaste adressen opslaan en met één tik kiezen
- Controles op kilometerstanden (overlap, ontbrekende kilometers, periode van de auto)
- Wijzigingshistorie van ritten
- Excel-export per jaar: overzicht, tabblad per auto, controle en wijzigingen
- Docker-installatie met SQLite

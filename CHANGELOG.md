# Changelog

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

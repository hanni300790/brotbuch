# Brotbuch

App für Home Assistant: Vorrat erfassen, sehen, welche Brote sich damit backen lassen, und mit Zeitplan und Backtimer backen.
Jede Person hat ihren eigenen Vorrat, das Rezeptbuch ist gemeinsam.

## Installieren

In Home Assistant im App-Store dieses Repository als Quelle hinzufügen und "Unser Brotbuch" installieren.

## Daten

Hier liegt nur das Programm. Rezepte, Vorräte und Einstellungen werden in Home Assistant gespeichert (`/data` der App) und gehören nicht in dieses Repository.

## Zugang von außen

Port 8080 ist für einen Cloudflare-Tunnel gedacht und antwortet nur mit gültiger Anmeldung über Cloudflare Access. Dafür `access_team` und `access_aud` eintragen. Ohne diese Angaben bleibt er gesperrt. `email_ich` ist die Adresse der Person, die in Home Assistant den gleichen Vorrat sehen soll.

## Versionen

Jede Version steht mit ihren Änderungen in [`brotbuch/CHANGELOG.md`](brotbuch/CHANGELOG.md) und unter [Releases](https://github.com/hanni300790/brotbuch/releases). Dieselben Hinweise zeigt die App unter "Versionshinweise" und Home Assistant beim Update.

Neue Version veröffentlichen:

1. In `brotbuch/config.yaml` die `version` erhöhen (Fehlerbehebung `2.3.1`, neue Funktion `2.4.0`, größerer Umbau `3.0.0`).
2. In `brotbuch/CHANGELOG.md` oben einen Abschnitt `## 2.4.0 (TT.MM.JJJJ)` mit den Änderungen ergänzen.
3. Auf `main` hochladen. Tag und Release legt GitHub dann automatisch an.

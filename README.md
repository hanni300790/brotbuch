# Brotbuch

App für Home Assistant: Vorrat erfassen, sehen, welche Brote sich damit backen lassen, und mit Zeitplan backen.
Jede Person hat ihren eigenen Vorrat, das Rezeptbuch ist gemeinsam.

## Installieren

In Home Assistant im App-Store dieses Repository als Quelle hinzufügen und "Unser Brotbuch" installieren.

## Daten

Hier liegt nur das Programm. Rezepte, Vorräte und Einstellungen werden in Home Assistant gespeichert (`/data` der App) und gehören nicht in dieses Repository.

## Zugang von außen

Port 8080 ist für einen Cloudflare-Tunnel gedacht und antwortet nur mit gültiger Anmeldung über Cloudflare Access. Dafür `access_team` und `access_aud` eintragen. Ohne diese Angaben bleibt er gesperrt. `email_ich` ist die Adresse der Person, die in Home Assistant den gleichen Vorrat sehen soll.

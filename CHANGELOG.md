# Changelog

Alle nennenswerten Änderungen an PriceScout. Versionen folgen [Semantic Versioning](https://semver.org/lang/de/).
Docker-Images: `ghcr.io/pyzyi/pricescout:<version>` bzw. `:latest`.

## 1.3.0

### Neu: Preisalarme & Benachrichtigungen
- **Preisalarme** für eine einzelne Shop-Seite oder als „bester Preis aller Shops“ (Shops + Geizhals/idealo).
  Anlegen direkt aus den Suchergebnissen (Glocke) oder manuell per Link; neue Seite **Alarme** mit
  aktuellem Preis, Preisverlauf (Sparkline), Tiefstpreis, Status und „Jetzt prüfen“.
- **Bedingungen:** Zielpreis (inkl. Versand, sofern bekannt), **wieder lieferbar**, Preissturz um X %,
  jeder neue Tiefstpreis; optional Meldung, wenn ein Alarm dauerhaft nicht geprüft werden kann.
- **Kanäle:** **Telegram** (eigener Bot, Verknüpfung per Einmal-Link, Befehle `/liste`, `/status`),
  **ntfy** (auch selbst gehostet), **Gotify**, **Discord**-Webhook – je mit Testknopf.
- **Einstellbare Intervalle** je Alarm (15 min bis 24 h) mit serverseitiger Untergrenze
  (`WATCH_MIN_INTERVAL`, `WATCH_MIN_INTERVAL_PRODUCT`), Standardintervall, Ruhezeiten.

### Zuverlässigkeit
- Benachrichtigungen liegen in einer persistenten **Outbox**: Wiederholung mit Backoff (bis ca. 2 Tage),
  Beachtung von `retry_after` (Telegram/Discord), Zustellung nach Ruhezeit statt Verwerfen, Protokoll.
- Prüfungen umgehen den Preis-Cache, laufen mit begrenzter Parallelität (`WATCH_CONCURRENCY`), ±10 %
  Jitter und gestaffelter Wiederholung bei Fehlern (5 → 15 → 60 min → Intervall).
- Atomare Leases (sicher auch mit mehreren Workern); Ergebnis, Verlauf und Nachricht werden in einer
  Transaktion gespeichert. Hysterese gegen Benachrichtigungs-Spam bei schwankenden Preisen und Lagerständen;
  unplausible Preisstürze (> 80 %) werden erst nach einer Bestätigungsprüfung gemeldet.

### Sicherheit & Datenschutz
- Bot-Token, Topics, Tokens, Webhook und Telegram-Chat-ID werden verschlüsselt gespeichert und nie an den
  Browser oder in Logs gegeben; Telegram-Verknüpfungscode nur als Hash, 10 min gültig, einmalig.
- Strikte Prüfung der Discord-Webhook-URL, Escaping aller Shop-Daten in Nachrichten, keine @-Erwähnungen.
- „Alle Daten löschen“ entfernt auch Alarme, Preisverläufe, Versandprotokoll und Telegram-Verknüpfung.
- Preisverläufe werden nach `WATCH_HISTORY_DAYS` (Standard 180), das Versandprotokoll nach 30 Tagen gelöscht.

## 1.2.0

### Verbessert
- **Genauere Treffer bei Varianten.** Kapazitäten und Größen werden jetzt auch mit Leerzeichen
  erkannt („4 TB“) und einheitlich verglichen (4000 GB = 4 TB). Angebote einer anderen Variante
  (z. B. 2 TB statt 4 TB) werden verworfen statt nur als „unsicher“ markiert. Datenraten wie
  „6 Gb/s“ und Zusatzangaben wie „256 MB Cache“ stören den Vergleich nicht mehr.
- Die Kapazität wird zusätzlich aus der Shop-Adresse gelesen, wenn der Produkttitel sie nicht nennt.
- Andere Produktlinien (IronWolf **Pro**, 990 **EVO**, iPhone 15 **Pro**) gelten höchstens als
  „unsicher“; abweichende Modellnummern (iPhone 14 statt 15) werden verworfen.
- Treffer mit passender Marke, Produktlinie und Kapazität gelten als sicher, auch wenn der Shoptitel
  Gattungswörter wie „Festplatte“ oder „CMR“ weglässt.
- Geizhals/idealo: Die passende Variante wird zuverlässiger gewählt (vorher konnte die 2-TB-Seite
  samt Händlerliste übernommen werden). Liefert die Portalsuche nichts, wird sie mit weniger
  allgemeinen Wörtern wiederholt; Produktseiten einer anderen Variante werden verworfen.
- Suchanfragen werden bereinigt („4 TB“ → „4TB“, ohne Satzzeichen).

## 1.1.0

- Standard-Stack mit schlankem Browser-Dienst (Firecrawl `playwright-service`) statt vollständigem
  Firecrawl: ca. 0,5–0,7 GB statt 1,3 GB RAM bei gleicher Ergebnisqualität. Vollständiges Firecrawl
  bleibt als `docker-compose.firecrawl.yml` verfügbar.
- App-Icon für ZimaOS, Unraid, Browser und Homescreen.

## 1.0.0

- Erste Version: Preisvergleich und Alternativensuche per Link, Name, EAN oder Foto; SearXNG,
  Geizhals und idealo; Barcode/OCR; Dark-UI; Docker-Varianten für ZimaOS und Unraid.

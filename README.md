# PriceScout

**Selbst gehostete Preis- und Alternativensuche, komplett lokal, ohne Tracking und ohne KI-Pflicht.**

Du gibst einen **Link**, einen **Produktnamen**, eine **EAN** oder ein **Foto** ein, und PriceScout

- **„Wo gibt’s das?“**: findet Shops, die genau dieses Produkt führen, und zeigt
  **günstigsten**, **teuersten** und **Median**-Preis sowie die mögliche Ersparnis.
- **„Alternativen“**: schlägt vergleichbare Produkte anderer Marken vor, wahlweise
  *günstiger*, *ähnlich teuer (±30 %)* oder *hochwertiger*.

Ergebnisse erscheinen **live** (Streaming), sobald ein Shop geprüft ist.

**Preisalarme:** Produkte oder einzelne Shop-Seiten beobachten und per **Telegram**, **ntfy**,
**Gotify** oder **Discord** benachrichtigt werden, sobald ein Zielpreis erreicht ist, der Artikel
**wieder lieferbar** ist, der Preis um X % fällt oder einen neuen Tiefstpreis erreicht.

![Startseite](docs/screenshots/home.png)

| Angebote | Alternativen |
|---|---|
| ![Angebote](docs/screenshots/offers.png) | ![Alternativen](docs/screenshots/alternatives.png) |

---

## Wie funktioniert das ohne KI?

| Schritt | Verfahren | KI nötig? |
|---|---|---|
| Produkt aus Link erkennen | schema.org **JSON-LD**, Microdata, OpenGraph, Heuristik | nein |
| Produkt aus Foto erkennen | **Barcode-Scan** (EAN/UPC via zxing-cpp), **OCR** (Tesseract) | nein |
| Shops finden | eigene **SearXNG**-Meta-Suche | nein |
| Komplette Händlerlisten | **Geizhals** und **idealo** (schema.org-Daten bzw. HTML-Liste der Produktseite) | nein |
| JavaScript-Shops lesen | eigener **Headless-Browser** (Firecrawl `playwright-service`, nur bei Bedarf) | nein |
| Gleiches Produkt erkennen | GTIN-Abgleich, Modellnummern, Token-Ähnlichkeit, Varianten-Check: Kapazität/Größe (4 TB ≠ 2 TB, 4000 GB = 4 TB), Produktlinie (Pro, Plus, EVO …), Modellnummer (iPhone 14 ≠ 15) | nein |
| Alternativen finden | Kategorie aus Breadcrumbs/JSON-LD, Kategorie-Listen (ItemList) | nein |
| Foto **ohne** Barcode/Text | optional **OpenRouter** (Vision-Modell) | nur dann, Opt-in |

Der Browser-Dienst ist der Rendering-Baustein aus dem Firecrawl-Projekt als einzelner Container
(Chromium, eigener SSRF-Schutz). Optional lässt sich auch ein vollständiges Firecrawl anbinden;
genutzt werden nur dessen KI-freie Endpunkte (`/scrape` mit `rawHtml`, `/search`).
In keinem Fall wird ein LLM-Schlüssel benötigt.

### Preisportale Geizhals & idealo

Im Modus „Wo gibt’s das?“ sucht PriceScout das Produkt parallel zur eigenen Websuche auch auf
**Geizhals** (`geizhals.de` / `.at` / `.eu`) und **idealo** (`idealo.de` / `.at`) und liest dort die
komplette Händlerliste inkl. Versandkosten aus. Shops, die mehrfach gefunden werden, erscheinen nur
einmal; Angebote aus Portalen tragen das Badge „via Geizhals“ bzw. „via idealo“. Im Modus
„Alternativen“ liefert die Geizhals-/idealo-Suche zusätzliche Kandidaten mit „ab“-Preis
(Zubehör wie Taschen, Kabel oder Polster wird herausgefiltert).

Pro Suche werden höchstens zwei Seiten je Portal abgerufen; die Ergebnisse werden 3 h lokal
zwischengespeichert. Beide Portale lassen sich unter *Einstellungen → Suche* einzeln abschalten.
**Hinweis:** Die Nutzungsbedingungen der Portale können automatisierte Abrufe einschränken. Die
Funktion ist für die private, nicht-kommerzielle Nutzung gedacht; die Verantwortung liegt beim Betreiber.

Der **OpenRouter-API-Key** ist ein optionales Feld in den Einstellungen und wird nur genutzt,
wenn du den KI-Fallback ausdrücklich aktivierst.

---

## Schnellstart

```bash
git clone https://github.com/Pyzyi/pricescout.git && cd pricescout
cp .env.example .env            # optional anpassen
docker compose up -d            # Standard: App + SearXNG + Browser-Dienst
# oder ganz sparsam ohne Browser-Dienst:
docker compose -f docker-compose.lite.yml up -d
```

Danach im Browser `http://<server-ip>:47821` öffnen.

| Variante | Container | RAM (ca.) | Wann? |
|---|---|---|---|
| `docker-compose.yml` | App, SearXNG, Browser-Dienst | 500–700 MB | **Standard** – volle Abdeckung inkl. JavaScript-Shops |
| `docker-compose.lite.yml` | App, SearXNG | 200–250 MB | Raspberry Pi, kleine NAS; reine JS-Shops liefern ggf. keinen Preis |
| `docker-compose.firecrawl.yml` | App, SearXNG, vollständiges Firecrawl (API, Worker, Playwright, Redis, RabbitMQ, Postgres) | 1,3–3 GB | nur wenn Firecrawl ausdrücklich gewünscht ist |

Standard- und Firecrawl-Variante liefern dieselbe Ergebnisqualität: Beide rendern Seiten mit
demselben Headless-Chromium, die Auswertung übernimmt in beiden Fällen PriceScout selbst.
Die RAM-Angaben sind typische Werte im Leerlauf; beim gleichzeitigen Rendern mehrerer Seiten
steigt der Bedarf des Browsers vorübergehend (Obergrenze: `BROWSER_MEM`, Standard 1 GB).
Der Browser-Dienst wird nur genutzt, wenn der schnelle Direktabruf eines Shops nicht reicht.

Beim ersten Start legt PriceScout automatisch eine passende SearXNG-Konfiguration
(mit zufälligem Secret und aktiviertem JSON-Format) in `APPDATA/searxng/` an.

### ZimaOS / CasaOS

ZimaOS kann Compose-Dateien importieren, aber keine Images bauen. Das fertige Multi-Arch-Image
(amd64 + arm64) wird per GitHub Actions nach `ghcr.io/pyzyi/pricescout:latest` veröffentlicht.

1. Inhalt von [`deploy/zimaos/docker-compose.yml`](deploy/zimaos/docker-compose.yml) kopieren
   (Variante mit vollständigem Firecrawl: `deploy/zimaos/docker-compose.firecrawl.yml`) – **nicht** die
   `docker-compose.yml` im Hauptverzeichnis: Deren `${VARIABLE:-Standard}`-Platzhalter versteht der ZimaOS-Import nicht.
2. ZimaOS → **App Store** → **＋** → **Benutzerdefinierte App installieren** → **Importieren**
   → Inhalt einfügen → **Installieren**.

Daten liegen unter `/DATA/AppData/pricescout`.

**Aktualisieren:** Die ZimaOS-Datei lädt das Image bei jedem Neustart der App neu
(`pull_policy: always`). Läuft trotzdem eine alte Version, in ZimaOS bei der App *Aktualisieren*
wählen oder die App entfernen und die Datei erneut importieren – die Daten unter
`/DATA/AppData/pricescout` bleiben erhalten.

**Umstieg von der früheren Firecrawl-Version (spart mindestens ca. 0,7 GB RAM):** App in ZimaOS entfernen
(die Daten unter `/DATA/AppData/pricescout` bleiben erhalten) und die neue
`deploy/zimaos/docker-compose.yml` importieren. Nur die Datei zu ersetzen reicht nicht, weil
Docker Compose nicht mehr benötigte Container (`pricescout-firecrawl`, `-redis`, `-rabbitmq`,
`-postgres`, `-playwright`) sonst weiterlaufen lässt. Alternativ per SSH:
`docker rm -f pricescout-firecrawl pricescout-redis pricescout-rabbitmq pricescout-postgres pricescout-playwright`.

**Umstieg mit Docker Compose (Unraid, Synology, Portainer, Kommandozeile):** nach dem Aktualisieren
`docker compose up -d --remove-orphans` ausführen, damit die alten Firecrawl-Container entfernt werden.
Wer weiterhin das vollständige Firecrawl nutzen möchte: `docker compose -f docker-compose.firecrawl.yml up -d`.

**Weboberfläche nicht erreichbar?** Im Log von `pricescout` muss
`Uvicorn running on http://0.0.0.0:47821` stehen. Steht dort ein anderer Port, passen
`PORT` und die rechte Zahl unter `ports` nicht zusammen.

### Unraid

- **Empfohlen:** Plugin *Docker Compose Manager* → neuer Stack → Inhalt von `docker-compose.yml`
  einfügen und in der `.env` setzen:
  `APPDATA=/mnt/user/appdata/pricescout`, `PUID=99`, `PGID=100`,
  `PRICESCOUT_IMAGE=ghcr.io/pyzyi/pricescout:latest`.
- **Nur die App:** Template [`deploy/unraid/pricescout.xml`](deploy/unraid/pricescout.xml) nach
  `/boot/config/plugins/dockerMan/templates-user/` kopieren (setzt eine vorhandene SearXNG-Instanz voraus;
  für JavaScript-Shops zusätzlich `ghcr.io/firecrawl/playwright-service` und `BROWSER_URL`).

### Synology, TrueNAS, Portainer, Proxmox-LXC

Funktioniert mit jeder Docker-Compose-Umgebung: `docker-compose.yml` als Stack importieren,
`APPDATA`, `PUID` und `PGID` passend setzen.

---

## Preisalarme & Benachrichtigungen

1. **Kanal einrichten** (Einstellungen → Benachrichtigungen), einer oder mehrere:
   - **Telegram:** Bei `@BotFather` mit `/newbot` einen Bot anlegen, Token einfügen, *Chat verknüpfen*
     klicken und im geöffneten Telegram auf **Starten** tippen. Fertig – der Bot antwortet nur deinem
     Chat (`/liste`, `/status`, `/hilfe`).
   - **ntfy:** Server (Standard `https://ntfy.sh` oder eigener) und ein langes, zufälliges Topic
     eintragen, in der ntfy-App abonnieren.
   - **Gotify:** Server-URL und App-Token.
   - **Discord:** Webhook-URL des Kanals (Kanaleinstellungen → Integrationen → Webhooks).
   - Mit **Test senden** prüfen.
2. **Alarm anlegen:** In den Suchergebnissen auf *Preisalarm anlegen* (bester Preis aller Shops)
   oder die Glocke bei einem Angebot (nur dieser Shop) klicken – oder unter **Alarme** einen Link eintragen.
3. **Bedingungen & Intervall wählen:** Zielpreis, wieder lieferbar, Preissturz in %, neuer Tiefstpreis;
   Prüfintervall 15 min bis 24 h.

| Typ | prüft | Mindestintervall |
|---|---|---|
| Shop-Seite | genau eine Seite (schnell, schonend) | `WATCH_MIN_INTERVAL` (15 min) |
| Alle Shops | komplette Suche inkl. Geizhals/idealo, günstigster lieferbarer Preis | `WATCH_MIN_INTERVAL_PRODUCT` (60 min) |

**Zuverlässigkeit:** Nachrichten werden zuerst gespeichert und dann zugestellt; schlägt der Versand
fehl (Internet weg, Dienst down, Rate-Limit), wird automatisch bis zu ca. 2 Tage lang wiederholt.
In der Ruhezeit gesammelte Nachrichten kommen danach. Fällt eine Prüfung aus, wird nach 5, 15 und
60 Minuten erneut versucht. Ein kurzzeitiges „ausverkauft“ oder ein Preis, der um den Zielpreis
pendelt, löst keine Nachrichtenflut aus.

## Konfiguration

Alle Optionen sind in [`.env.example`](.env.example) dokumentiert. Die wichtigsten:

| Variable | Standard | Bedeutung |
|---|---|---|
| Port | `47821` | Weboberfläche; zum Ändern in der Compose-Datei die linke Zahl unter `ports` anpassen |
| `APPDATA` | `./data` | Datenverzeichnis |
| `PUID` / `PGID` | `1000` | Dateibesitzer (Unraid: `99`/`100`) |
| `APP_PASSWORD` | leer | Optionaler Passwortschutz (HTTP Basic) |
| `MAX_CONCURRENCY` | `6` | parallele Abrufe |
| `MAX_RESULTS` | `12` | geprüfte Shops pro Suche |
| `CACHE_TTL_SECONDS` | `21600` | Cache-Dauer für Shopseiten |
| `WITH_OCR` | `true` | Tesseract ins Image bauen |
| `BROWSER_URL` | `http://browser:3000` | Browser-Dienst für JavaScript-Shops; `off` deaktiviert ihn (Container dann besser ganz weglassen: `docker-compose.lite.yml`) |
| `BROWSER_TIMEOUT` | `25` | max. Sekunden pro gerenderter Seite |
| `BROWSER_PAGES` | `3` | gleichzeitig gerenderte Seiten (mehr = schneller, aber mehr RAM) |
| `FIRECRAWL_URL` | `off` | optional vollständiges Firecrawl (nur `docker-compose.firecrawl.yml`) |
| `SEARCH_PROVIDER` | `searxng` | `firecrawl` nutzt Firecrawl `/search` (nur mit Firecrawl-Variante) |
| `TZ` | `Europe/Berlin` | Zeitzone (Ruhezeiten der Benachrichtigungen) |
| `WATCH_ENABLED` | `true` | Preisalarme (Hintergrundprüfung) ein/aus |
| `WATCH_MIN_INTERVAL` | `15` | kleinstes Prüfintervall für Shop-Seiten (Minuten) |
| `WATCH_MIN_INTERVAL_PRODUCT` | `60` | kleinstes Intervall für „alle Shops“ (Minuten) |
| `WATCH_CONCURRENCY` | `2` | gleichzeitige Alarm-Prüfungen |
| `WATCH_MAX` | `100` | maximale Anzahl Alarme |
| `WATCH_HISTORY_DAYS` | `180` | Aufbewahrung des Preisverlaufs |

In der **Weboberfläche → Einstellungen** lassen sich außerdem Shop-Ausschlüsse, Verlauf,
Browser-Dienst, Preisportale, Benachrichtigungskanäle und der optionale OpenRouter-Key verwalten.

> **Hinweis zum Netzwerk:** PriceScout ist für den Betrieb im Heimnetz gedacht. Für den Zugriff
> von außen bitte einen Reverse-Proxy mit HTTPS (z. B. Nginx Proxy Manager, Traefik, Caddy)
> und `APP_PASSWORD` verwenden. Hinter einem Proxy `FORWARDED_ALLOW_IPS` auf dessen IP setzen.

---

## Performance

- **Smart Fetch:** Erst schneller Direktabruf (~0,3 s), Headless-Browser nur bei
  JavaScript-Shops, Bot-Schutz oder fehlendem Preis.
- **Wenig RAM:** Die App selbst braucht ca. 80–100 MB. Der größte Posten ist Chromium (ca. 300 MB);
  statt des vollständigen Firecrawl-Stacks (Postgres, RabbitMQ, Redis, mehrere Worker) läuft
  standardmäßig nur dessen Browser-Baustein – mindestens ca. 0,7 GB weniger bei gleicher Ergebnisqualität.
- **Parallel & Streaming:** Shops werden parallel geprüft (begrenzt über `MAX_CONCURRENCY`),
  Ergebnisse erscheinen sofort.
- **Cache:** SQLite (WAL) für Suchergebnisse und Shopseiten; wiederholte Suchen in Millisekunden.
- **Schlanker Stack:** FastAPI + uvloop + httptools, HTTP/2-Connection-Pool, `selectolax`
  (Lexbor, C-Parser), `orjson`; Frontend ohne Framework (~16 KB HTML/CSS/JS gzip,
  Schriften 140 KB, langfristig gecacht).
- **Circuit Breaker:** Ist der Browser-Dienst nicht erreichbar, wird er 60 s übersprungen, statt jede
  Anfrage auszubremsen.

---

## Qualität & Datenschutz

- [`docs/ISO25010.md`](docs/ISO25010.md): Umsetzung aller Qualitätsmerkmale nach ISO/IEC 25010:2023
- [`docs/DSGVO.md`](docs/DSGVO.md): Datenschutzkonzept, TOMs, Hinweise für Betreiber
- [`docs/ARCHITEKTUR.md`](docs/ARCHITEKTUR.md): Aufbau, Datenfluss, Erweiterung

## Entwicklung

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
pytest -q && ruff check app tests
DATA_DIR=./data BROWSER_URL=off SEARXNG_URL=http://localhost:8888 uvicorn app.main:app --reload
```

## Lizenz

MIT. Die mitgelieferten Schriften *Geist* / *Geist Mono* stehen unter der SIL Open Font License 1.1
(`app/static/fonts/OFL-LICENSE.txt`).

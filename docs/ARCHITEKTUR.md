# Architektur

```mermaid
flowchart LR
    B[Browser<br/>Vanilla JS] -- "POST /api/search (SSE)" --> A[PriceScout<br/>FastAPI]
    B -- "/api/img (Bild-Proxy)" --> A
    A -- "JSON-Suche" --> S[SearXNG]
    S --> E[(Suchmaschinen)]
    A -- "Direktabruf (schnell)" --> W[(Shops)]
    A -- "POST /scrape (nur bei Bedarf)" --> P[Browser-Dienst<br/>Headless-Chromium]
    P -- "über eigenen SSRF-Proxy" --> W
    A -. "optional: /v2/scrape" .-> F[Firecrawl<br/>vollständig]
    A --- D[(SQLite<br/>Cache · Settings · Verlauf)]
    A -. "optional, Opt-in" .-> O[OpenRouter]
```

## Module

| Pfad | Aufgabe |
|---|---|
| `app/main.py` | HTTP-API, SSE-Streaming, Bild-Proxy, Einstellungen, statische Dateien |
| `app/config.py` | Konfiguration ausschließlich über Umgebungsvariablen |
| `app/db.py` | SQLite (WAL): Einstellungen, verschlüsselte Secrets, Cache, Verlauf, Housekeeping |
| `app/security.py` | SSRF-Schutz, URL-Bereinigung, Rate-Limit, Basic Auth, Sicherheits-Header |
| `app/identify.py` | Eingabe → `Identity`: Link, Text, EAN, Bild (Barcode → OCR → optional KI) |
| `app/extract/price.py` | Preis-Parser für DE/EN/CH-Formate und Währungen |
| `app/extract/product.py` | Produkt-Extraktion: JSON-LD → Microdata → Meta → Heuristik; Breadcrumbs, ItemList |
| `app/matching.py` | Produktabgleich (GTIN, Modellnummern, Varianten, Token-Ähnlichkeit), Kategorie-Ableitung |
| `app/providers/` | I/O: HTTP-Clients (intern / öffentlich mit IP-Pinning), SearXNG, Suche mit Fallback, Smart Fetch mit Cache |
| `app/providers/render.py` | Renderer-Auswahl (Browser-Dienst → optional Firecrawl), Prüfung der finalen URL |
| `app/providers/browser.py` | Client für den Browser-Dienst (Firecrawl `playwright-service`), Circuit Breaker, Größenlimit |
| `app/extract/schema.py` | Robuste Helfer für schema.org-Daten (JSON-LD, Microdata) |
| `app/providers/portals.py` | Geizhals/idealo: Suche + Händlerliste (JSON-LD bzw. HTML), Cache 3 h |
| `app/services/offers.py` | Use-Case „Wo gibt’s das?“ |
| `app/services/alternatives.py` | Use-Case „Alternativen“ |
| `app/llm.py` | Optionaler OpenRouter-Fallback |
| `app/alerts/rules.py` | Reine Auswertungslogik der Alarme (Zielpreis, lieferbar, Preissturz, Tiefstpreis, Hysterese) |
| `app/alerts/observe.py` | Aktuellen Preis erheben (eine Seite bzw. komplette Angebotssuche), ohne Preis-Cache |
| `app/alerts/store.py` | Datenzugriff: Alarme, Preisverlauf, Outbox, atomare Leases (Transaktionen) |
| `app/alerts/scheduler.py` | Hintergrund-Dienste: Prüf-Scheduler, Outbox-Versand, Start/Stopp im Lifespan |
| `app/alerts/outbox.py` | Zustellung mit Wiederholung, Backoff, `retry_after`, Ruhezeiten |
| `app/alerts/channels.py` | Kanäle Telegram, ntfy, Gotify, Discord; Validierung, Escaping, fehlerfeste Texte |
| `app/alerts/telegram.py` | Bot: Verknüpfung per Einmal-Code, Befehle, Long-Polling |
| `app/alerts/api.py` | REST-API `/api/watches`, `/api/notify` |
| `app/static/` | UI (HTML/CSS/JS, lokale Schriften) |

## Ablauf „Wo gibt’s das?“

1. **Identifikation:** Link → Produktseite lesen (GTIN, Marke, MPN, Preis); Bild → Barcode/OCR.
2. **Abfragen:** GTIN, „Name kaufen“, „Name preis“, ggf. „Marke MPN“, parallel ausgeführt.
3. **Filter:** keine Nicht-Shops (Video, Foren, Wikis), max. ein Treffer pro Domain, Shop-Ausschlüsse.
4. **Prüfen:** Seiten parallel abrufen (Cache → direkt → Browser-Dienst), Produkt extrahieren.
5. **Abgleich:** `match_score` ≥ 0,6 sicher, 0,45–0,6 unsicher (ausgeblendet), sonst verworfen.
6. **Preisportale (parallel zu 2–5):** Geizhals/idealo-Suche → passendsten Treffer per
   `match_score` wählen (GTIN nicht strikt, da Portale teils abweichende Varianten-EANs führen) →
   Händlerliste der Produktseite übernehmen. Alle Quellen laufen über `merge_streams` zusammen;
   Dubletten werden per normalisiertem Shopnamen (`shop_key`) entfernt, die erste Quelle gewinnt.
7. **Statistik:** Min/Max/Median/Ø/Spanne über lieferbare Shop-Angebote (ohne Preisportal-„ab“-Preise),
   jeweils inkl. Versand, sofern der Shop die Versandkosten angibt.

## Ablauf „Alternativen“

1. Kategorie aus Breadcrumbs/JSON-LD, sonst Produkttitel ohne Marke, Modellnummer und Einheiten.
2. Suche nach „Kategorie kaufen“, „beste Kategorie <Jahr>“, „Kategorie vergleich“.
3. Produktseiten **und** Kategorie-Listen (schema.org `ItemList`) auswerten; zusätzlich Kategorie-Suche
   auf Geizhals/idealo (Treffer mit „ab“-Preis und Angebotszahl, Zubehör gefiltert).
4. Filtern: nicht das Originalprodukt, optional andere Marken, Preisbereich, Duplikate.
5. Sortierung nach Relevanz (Kategorie-Ähnlichkeit) oder Preis.
6. Optional: KI-Vorschläge (OpenRouter) als zusätzliche Kandidaten, die dann **regelbasiert**
   mit echten Shoppreisen verifiziert werden.

## Ablauf Preisalarm

```
Scheduler (alle 20 s, ein Prozess per Lease)
  └─ fällige Alarme atomar reservieren (Lease-Token je Reservierung, max. WATCH_CONCURRENCY)
       └─ observe(): Shop-Seite bzw. find_offers() ohne Preis-Cache
            └─ rules.evaluate(): neuer Zustand + Ereignisse (Hysterese, Bestätigung)
                 └─ EINE Transaktion: Zustand, Verlaufspunkt, Outbox-Einträge je Kanal
Outbox (alle 15 s bzw. sofort): Eintrag atomar reservieren → senden → gesendet / Wiederholung / fehlgeschlagen
Telegram: Long-Polling nur bei offenem Verknüpfungscode oder aktivierten Befehlen
```

## Ereignisse (SSE)

`progress` · `tick` · `identity` · `offer` · `alternative` · `summary` · `error` · `done`.
Jedes Ereignis ist eine Zeile `data: {json}`.

# Datenschutzkonzept (DSGVO)

> Dieses Dokument beschreibt die datenschutzrelevanten Eigenschaften der Software. Es ersetzt keine
> Rechtsberatung. Verantwortlicher im Sinne von Art. 4 Nr. 7 DSGVO ist, wer eine PriceScout-Instanz betreibt.

## 1. Grundsätze (Art. 5 DSGVO)

| Grundsatz | Umsetzung |
|---|---|
| Datenminimierung | Keine Konten, keine IP-Speicherung, Tracking-Parameter werden aus URLs entfernt, Bilder nur im RAM |
| Speicherbegrenzung | Cache läuft ab (Standard 6 h), Verlauf mit Löschfrist (Standard 30 Tage), stündliches Housekeeping |
| Zweckbindung | Daten werden ausschließlich zur Durchführung der jeweiligen Suche verwendet |
| Integrität & Vertraulichkeit | Verschlüsselt gespeicherter API-Key (Schlüssel per `APP_SECRET` trennbar), gehärtete Container, CSP, optionaler Passwortschutz |
| Transparenz | Datenschutzseite in der App (`/datenschutz.html`), Systemstatus und Einstellungen einsehbar |

## 2. Privacy by Design & by Default (Art. 25 DSGVO)

- Suchverlauf **standardmäßig deaktiviert**.
- KI-Fallback (OpenRouter) **standardmäßig deaktiviert** und nur mit eigenem API-Key nutzbar.
- **Keine externen Ressourcen** im Frontend: Schriften lokal, keine CDNs, keine Analyse-Tools, keine Cookies.
- **Bild-Proxy:** Produktbilder werden über den Server geladen, der Browser der Nutzenden baut keine
  Verbindung zu Shops oder deren Trackern auf.
- `Referrer-Policy: no-referrer` und `rel="noreferrer"` auf allen Shop-Links: Shops erfahren nicht,
  dass die Suche über PriceScout erfolgte.
- Hochgeladene Bilder werden nie gespeichert; für den optionalen KI-Fallback wird ein neues JPEG
  ohne EXIF-/GPS-Metadaten erzeugt.

## 3. Verarbeitungen im Überblick

| Verarbeitung | Daten | Empfänger | Speicherdauer |
|---|---|---|---|
| Websuche | Suchbegriff | Suchmaschinen über eigene SearXNG-Instanz (anonymisiert, Server-IP) | keine (Cache ≤ 3 h lokal) |
| Preisportale (abschaltbar) | Suchbegriff bzw. EAN, Produkt-URL | Geizhals (AT) bzw. idealo (DE), Server-IP, neutraler User-Agent | Cache ≤ 3 h lokal |
| Shopabruf | URL der Shopseite | jeweiliger Shop (Server-IP, neutraler User-Agent) | Cache ≤ 6 h lokal |
| Bilderkennung | Bild | lokal (zxing-cpp, Tesseract) | nur Arbeitsspeicher |
| KI-Fallback (optional) | Bild bzw. Produktname | OpenRouter Inc., USA | gemäß OpenRouter; Anfrage mit `data_collection: deny` |
| Verlauf (optional) | Suchbegriff, Preisstatistik | lokal | bis Löschfrist |
| Rate-Limit | Hash der Client-IP | lokal im RAM | ≤ 60 s, nie persistent |
| Preisalarme (optional) | Produktname bzw. Shop-Link, Bedingungen, Preisverlauf | lokal | bis zur Löschung des Alarms; Verlauf ≤ `WATCH_HISTORY_DAYS` (180 Tage) |
| Benachrichtigungen (optional, Opt-in je Kanal) | Titel, Produktname, Preis, Shop-Link | Telegram (Telegram FZ-LLC, VAE), Discord (Discord Inc., USA), ntfy.sh (Betreiber des gewählten Servers; selbst gehostet = lokal), Gotify (selbst gehostet) | gemäß Anbieter; lokales Versandprotokoll 30 Tage |
| Telegram-Verknüpfung | Chat-ID | lokal, verschlüsselt | bis „Verknüpfung lösen“ bzw. „Alle Daten löschen“ |

## 4. Drittlandübermittlung (Art. 44 ff. DSGVO)

Nur beim optional aktivierten KI-Fallback werden Daten an OpenRouter (USA) übermittelt. Betreiber
sollten vor Aktivierung prüfen, ob eine Rechtsgrundlage besteht (z. B. EU-US Data Privacy Framework,
Standardvertragsklauseln) und ob überhaupt personenbezogene Daten betroffen sind. In der UI wird
vor der Übertragung gewarnt. Ohne Aktivierung findet **keine** Drittlandübermittlung durch PriceScout statt.

Benachrichtigungen sind standardmäßig aus und werden je Kanal aktiv eingeschaltet. Nachrichten
enthalten nur Produktname, Preis, Shop und Link – keine Daten über Nutzer oder deren Geräte. Wer
Drittlandübermittlungen vermeiden will, nutzt einen **selbst gehosteten ntfy- oder Gotify-Server**;
dann verlässt keine Benachrichtigung das eigene Netz.

## 5. Betroffenenrechte

- **Auskunft (Art. 15):** Gespeichert werden höchstens Verlauf, Cache und Einstellungen. Der Verlauf
  ist unter *Verlauf* vollständig einsehbar.
- **Löschung (Art. 17):** *Einstellungen → Alle Daten löschen* entfernt Verlauf, Cache, Einstellungen
  und API-Key sofort (inkl. `VACUUM` der Datenbank). Einzelne Verlaufseinträge sind separat löschbar.
- **Widerspruch / Einschränkung:** Verlauf und KI-Fallback jederzeit abschaltbar.

## 6. Technische und organisatorische Maßnahmen (Art. 32 DSGVO)

- Verschlüsselung gespeicherter Geheimnisse (Fernet). Schlüssel aus `APP_SECRET` oder aus einer
  Schlüsseldatei (`0600`) im Datenverzeichnis; für getrennte Backups `APP_SECRET` verwenden.
- Zugriffsschutz: optional `APP_PASSWORD`; für Zugriff aus dem Internet Reverse-Proxy mit TLS empfohlen.
- Container-Härtung: Non-Root, Read-only-Dateisystem, `no-new-privileges`, minimale Capabilities.
- Schutz vor SSRF/Missbrauch, Rate-Limit, Upload-Limits.
- Logs von PriceScout enthalten keine Suchbegriffe und keine personenbezogenen Daten; Log-Rotation (5 MB × 2).
  Der Browser-Dienst protokolliert die von ihm abgerufenen Shop-URLs (ohne Nutzerbezug); sein Log
  ist deshalb auf 1 MB begrenzt und wird überschrieben.

## 7. Checkliste für Betreiber

- [ ] Instanz nur im Heimnetz oder hinter Reverse-Proxy mit HTTPS und Passwort betreiben.
- [ ] Bei Nutzung durch Dritte (Familie, Team): `/datenschutz.html` um Name/Anschrift des
      Verantwortlichen ergänzen.
- [ ] Bei Nutzung im Unternehmen: Eintrag ins Verzeichnis von Verarbeitungstätigkeiten (Art. 30).
- [ ] KI-Fallback nur nach Prüfung der Drittlandübermittlung aktivieren.
- [ ] `APP_SECRET` setzen, wenn das Datenverzeichnis gesichert/verschoben wird.

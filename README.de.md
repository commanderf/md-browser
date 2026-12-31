# Markdown-Browser

[English](README.md) | **Deutsch**

Ein schlanker, selbst gehosteter, passwortgeschützter Read-only-Web-Viewer für einen bestehenden Ordner mit Markdown-Dateien. Auf ein Verzeichnis zeigen lassen – zum Beispiel per Docker Compose – und die Dokumente im Browser lesen und durchsuchen. Kein Import, keine Datenbankmigration und keine Umwandlung nötig: Die Dateien bleiben, wo sie sind.

Die Anwendung ist ein einzelner Python-Dienst mit eingebettetem HTML/CSS/JS-Frontend.

## Funktionen

- **Read-only-Markdown-Viewer** mit Tabellen, Fußnoten, Codeblöcken, Inhaltsverzeichnis sowie hellem und dunklem Design.
- **Volltextsuche** über SQLite FTS5 in Titeln, Überschriften und Text, mit Kontext-Snippets und Umlaut-/Diakritik-Toleranz.
- **Ordnerbaum** nach obersten Ordnern gruppiert; das aktive Dokument wird hervorgehoben und aufgeklappt. Die Einträge sind echte Links (`/?doc=…` bzw. `/?file=…`): Ein normaler Klick bleibt im selben Tab, Mittelklick, Strg/Cmd/Shift-Klick oder das Kontextmenü öffnen Dokumente und Dateien in einem neuen Tab. Der Dokumentbaum links und das Inhaltsverzeichnis rechts lassen sich jeweils über einen Knopf in ihrer Kopfzeile einklappen und über eine schmale Leiste am Rand wieder einblenden, um auf schmalen Bildschirmen mehr Lesefläche zu gewinnen; der Zustand wird im Browser gespeichert.
- **Metadateien standardmäßig ausgeblendet:** `AGENTS.md`, `TODO.md`, `ISSUES.md`, `HANDOFF.md`, `LICENSE.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`. Ein Schalter in der Oberfläche blendet sie in Baum und Suche ein; die Liste lässt sich in der Konfiguration überschreiben.
- **Weitere Dateien:** Relative Links in Markdown auf Text-/Konfigurationsdateien (`Dockerfile`, `docker-compose.yml`, YAML, JSON, Skripte, `.env.example`, …) öffnen einen schreibgeschützten Code-Viewer mit Kopieren-Schaltfläche. Ein Schalter kann Konfig-/Infrastrukturdateien zusätzlich im Baum anzeigen.
- **Assets:** Relative Bilder und PDFs werden über eine Whitelist ausgeliefert; ein Klick auf ein Bild im Dokument öffnet es groß in einer Lightbox (Schließen per Klick, `×` oder `Esc`); externe Bilder werden per Content-Security-Policy blockiert.
- **Mobilfreundliche Oberfläche:** kompaktes Menü „Ansicht“ für Anzeigeoptionen, Aktualisieren, Design und Abmelden.
- **Aktualisierung:** Der Index wird bei Zugriffen inkrementell nachgeführt; ein Aktualisieren-Knopf erzwingt ein vollständiges Neulesen und lädt Dokument/Datei/Suche neu, ohne den Dienst neu zu starten.
- **Keine externen Anfragen:** keine CDNs, Web-Fonts, Analyse oder Telemetrie. Alles wird von der Anwendung selbst ausgeliefert.
- **Von Grund auf schreibgeschützt:** Es gibt keine Schreib-, Lösch-, Umbenennungs- oder Upload-Endpunkte.

## Schnellstart (Docker Compose)

Voraussetzungen: Docker Engine mit Compose v2.

```bash
git clone https://github.com/commanderf/md-browser.git
cd md-browser

cp .env.example .env
# In .env DOCS_DIR auf den Ordner mit den Markdown-Dateien setzen.
# Optional: MDB_HOST_PORT ändern (Standard: 8101).

docker compose build
docker compose run --rm md-browser passwd --username admin
docker compose up -d
```

<http://localhost:8101> (oder den in `MDB_HOST_PORT` gesetzten Host-Port) öffnen und mit dem gerade angelegten Benutzer und Passwort anmelden.

Die Compose-Datei bindet den Dokumentordner read-only ein und legt Konfiguration und Suchindex in Named Volumes ab. Der erste `passwd`-Befehl fragt das Passwort zweimal ab; gespeichert wird nur ein scrypt-Hash im Konfigurations-Volume.

### Ersten Benutzer per Umgebungsvariablen anlegen

Alternativ kann der erste Benutzer beim ersten Start angelegt werden:

```bash
MDB_USERNAME=admin MDB_PASSWORD='choose-a-strong-password' docker compose up -d --build
# Nach dem ersten Start MDB_PASSWORD aus der Umgebung entfernen und neu erzeugen:
docker compose up -d --force-recreate
```

Die Umgebungsvariablen werden nur verwendet, wenn `/config/config.json` noch nicht existiert. Spätere Starts überschreiben die Konfiguration nicht. Ein Secret kann auch per `MDB_PASSWORD_FILE` übergeben werden (erste Zeile = Passwort).

### Container steuern

```bash
docker compose ps
docker compose logs -f md-browser
docker compose restart
docker compose down
docker compose up -d --build
```

Passwort jederzeit ändern:

```bash
docker compose run --rm md-browser passwd --username admin
```

## Konfiguration

Einstellungen für `docker-compose.yml` kommen aus der Umgebung oder einer lokalen `.env` (siehe `.env.example`):

| Variable | Standard | Zweck |
| --- | --- | --- |
| `DOCS_DIR` | `./docs` | Host-Ordner mit Markdown-Dateien; read-only auf `/data/git` gemountet |
| `MDB_HOST_PORT` | `8101` | Veröffentlichter Host-Port; der Container lauscht auf `8101` |
| `MDB_USERNAME` | `admin` | Anfänglicher Benutzername (nur bei noch fehlender Konfiguration) |
| `MDB_PASSWORD` | leer | Anfangspasswort (nur erster Start; besser `passwd` oder `MDB_PASSWORD_FILE`) |
| `MDB_PASSWORD_FILE` | leer | Datei, deren erste Zeile das Anfangspasswort ist (z. B. Docker Secret) |
| `MDB_ROOT`, `MDB_CONFIG`, `MDB_CACHE_DIR` | im Image gesetzt | Interne Container-Pfade; normalerweise unverändert lassen |

Im Container:

- `/data/git` – read-only Markdown-Ordner
- `/config/config.json` – Login-/Konfigurationsdatei im Named Volume `md-browser_md-browser-config`
- `/cache/index.sqlite` – SQLite-Suchindex im Named Volume `md-browser_md-browser-cache`

Optionale Schlüssel in `config.json`: `default_doc` (relativer Pfad zum Startdokument, z. B. `INDEX.md`), `hidden_names` (Liste der als Metadateien ausgeblendeten Dateinamen), `root_label` (Ordnername in Login-Seite und Begrüßungstext; Standard ist der Name des Wurzelordners) und `secure_cookie` (`true`, falls TLS durch einen Proxy terminiert wird, der kein `X-Forwarded-Proto` sendet).

## Betrieb ohne Docker

Voraussetzungen: Python 3.11+ und das Paket `markdown` (getestet mit `markdown==3.4.1`).

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install markdown==3.4.1

python3 md_browser.py passwd --username admin
python3 md_browser.py serve --root /path/to/your/markdown --bind 127.0.0.1 --port 8101
```

Die Standardkonfiguration liegt in `~/.config/md-browser/config.json`, der Index wird in `~/.cache/md-browser/` zwischengespeichert. Umgebungsvariablen `MDB_CONFIG`, `MDB_ROOT`, `MDB_CACHE_DIR`, `MDB_BIND` und `MDB_PORT` werden ebenfalls unterstützt.

## Reverse Proxy und HTTPS

Die App läuft unter `/` und funktioniert hinter einem Reverse Proxy ohne Pfad-Rewrites. Den Host auf den veröffentlichten Port (Standard `8101`) leiten. Am Proxy `X-Forwarded-Proto: https` setzen oder `"secure_cookie": true` in `config.json` eintragen, damit das Session-Cookie das `Secure`-Flag erhält. Bei Zugriff außerhalb eines vertrauenswürdigen lokalen Netzes HTTPS verwenden.

## Sicherheitshinweise

- **Read-only:** keine Schreib-, Lösch-, Umbenennungs- oder Upload-Endpunkte; der Dokumentordner ist read-only gemountet.
- **Login:** Benutzername/Passwort mit scrypt-Hash; Sitzungen über HMAC-signierte Cookies (`HttpOnly`, `SameSite=Lax`, 30 Tage).
- **Ratenbegrenzung:** 8 fehlgeschlagene Anmeldeversuche pro 10 Minuten und IP, danach HTTP 429.
- **Pfadschutz:** Dateien müssen innerhalb des konfigurierten Wurzelordners liegen; `..`-Segmente, versteckte Pfade (außer ausdrücklich erlaubten Dotfiles wie `.env.example`) und Symlinks aus dem Wurzelordner heraus werden abgewiesen. Abhängigkeits-/Build-Ordner (`.git`, `node_modules`, `vendor`, `coverage`, `target`, `build`, `dist`, virtuelle Umgebungen) werden übersprungen.
- **Datei-Viewer:** nur Text-/Konfigurations-Endungen, maximal 1 MB pro Datei; Binärdateien und `.env` werden abgewiesen.
- **Container:** läuft als unprivilegierter Benutzer `mdb` (UID/GID 1000) mit read-only Dokument-Mount.
- **Inhaltsvertrauen:** Gerendertes Markdown kann vom Benutzer eingebettetes HTML enthalten; entfernt werden nur `script`, `iframe`, `object`, `embed` und gefährliche URL-Schemata. Nur vertrauenswürdige Markdown-Dateien in den Ordner legen.

## Grenzen

- Die Suche umfasst nur Markdown-Dateien (SQLite FTS5).
- Andere Dateien sind über relative Links oder den optionalen Datei-Schalter sichtbar, werden aber nicht volltextindexiert.
- Keine Bearbeitung, kein Upload und keine Dateiverwaltung.
- Kein Syntax-Highlighting und kein Mermaid-Rendering.

## Lizenz

Lizenziert unter der **PolyForm Noncommercial License 1.0.0** – freie Nutzung, Änderung und Weitergabe für nichtkommerzielle Zwecke. Kommerzielle Nutzung ist nicht erlaubt. Siehe [`LICENSE`](LICENSE) und <https://polyformproject.org/licenses/noncommercial/1.0.0>.

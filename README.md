# Markdown Browser

**English** | [Deutsch](README.de.md)

A lightweight, self-hosted, password-protected read-only web viewer for an existing folder of Markdown files. Point it at a directory – for example through Docker Compose – and read and search your documents in a browser. No import, database migration or conversion is required: the files stay where they are.

The application is a single Python service with an embedded HTML/CSS/JS frontend.

## Features

- **Read-only Markdown viewer** with tables, footnotes, code blocks, a table of contents and dark/light themes.
- **Full-text search** powered by SQLite FTS5 across titles, headings and body text, with contextual snippets and umlaut/diacritic tolerance.
- **Folder tree** grouped by top-level folders; the active document is highlighted and expanded. Tree entries are real links (`/?doc=…` / `/?file=…`): a normal click stays in the same tab, while middle-click, Ctrl/Cmd/Shift-click or the context menu open documents and files in a new tab. Both the document tree on the left and the table of contents on the right can be collapsed with a button in their header and restored from a slim edge tab, freeing more reading space on narrow screens; the state is remembered in the browser.
- **Meta files hidden by default:** `AGENTS.md`, `TODO.md`, `ISSUES.md`, `HANDOFF.md`, `LICENSE.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`. A UI toggle shows them in the tree and search; the list can be overridden in the configuration.
- **Other files:** relative links in Markdown to text/config files (`Dockerfile`, `docker-compose.yml`, YAML, JSON, scripts, `.env.example`, …) open in a read-only code viewer with a copy button. A UI toggle can additionally show configuration/infrastructure files in the tree.
- **Assets:** relative images and PDFs are served through a whitelist; clicking an image in a document opens it large in a lightbox (close by click, `×`, or `Esc`); external images are blocked by the Content Security Policy.
- **Mobile-friendly UI:** a compact “View”/“Ansicht” menu for display options, refresh, theme and logout.
- **Refresh:** the index is updated incrementally on requests; a refresh button forces a full rescan and reloads the current document/file/search view without restarting the service.
- **No external requests:** no CDNs, web fonts, analytics or telemetry. Everything is served by the application itself.
- **Read-only by design:** there are no write, delete, rename or upload endpoints.

## Quick start (Docker Compose)

Requirements: Docker Engine with Compose v2.

```bash
git clone https://github.com/commanderf/md-browser.git
cd md-browser

cp .env.example .env
# Edit .env and set DOCS_DIR to the folder containing your Markdown files.
# Optional: change MDB_HOST_PORT (default: 8101).

docker compose build
docker compose run --rm md-browser passwd --username admin
docker compose up -d
```

Open <http://localhost:8101> (or the host port configured in `MDB_HOST_PORT`) and log in with the user and password you just created.

The Compose file mounts the document folder read-only and keeps configuration and the search index in named volumes. The first `passwd` command prompts for the password twice; the password is stored only as a scrypt hash in the configuration volume.

### Creating the first user with environment variables

Alternatively, the first user can be created during the first start:

```bash
MDB_USERNAME=admin MDB_PASSWORD='choose-a-strong-password' docker compose up -d --build
# After the first start, remove MDB_PASSWORD from the environment and recreate the container:
docker compose up -d --force-recreate
```

The environment variables are only used when `/config/config.json` does not exist yet. Later starts never overwrite the configuration. A secret can also be supplied via `MDB_PASSWORD_FILE` (first line is the password).

### Managing the container

```bash
docker compose ps
docker compose logs -f md-browser
docker compose restart
docker compose down
docker compose up -d --build
```

Change the password at any time:

```bash
docker compose run --rm md-browser passwd --username admin
```

## Configuration

Settings for `docker-compose.yml` are read from the environment or a local `.env` file (see `.env.example`):

| Variable | Default | Purpose |
| --- | --- | --- |
| `DOCS_DIR` | `./docs` | Host folder with Markdown files; mounted read-only at `/data/git` |
| `MDB_HOST_PORT` | `8101` | Published host port; the container listens on `8101` |
| `MDB_USERNAME` | `admin` | Initial username (only when no config exists yet) |
| `MDB_PASSWORD` | empty | Initial password (first start only; prefer `passwd` or `MDB_PASSWORD_FILE`) |
| `MDB_PASSWORD_FILE` | empty | File whose first line is the initial password (e.g. a Docker secret) |
| `MDB_ROOT`, `MDB_CONFIG`, `MDB_CACHE_DIR` | set in image | Internal container paths; normally leave unchanged |

Inside the container:

- `/data/git` – read-only Markdown folder
- `/config/config.json` – login/config file in the named volume `md-browser_md-browser-config`
- `/cache/index.sqlite` – SQLite search index in the named volume `md-browser_md-browser-cache`

Optional keys in `config.json`: `default_doc` (relative path of the start document, e.g. `INDEX.md`), `hidden_names` (list of filenames hidden as meta files), `root_label` (folder name shown in the login page and welcome text; defaults to the name of the served root folder) and `secure_cookie` (`true` if TLS is terminated by a proxy that does not send `X-Forwarded-Proto`).

## Running without Docker

Requirements: Python 3.11+ and the `markdown` package (tested with `markdown==3.4.1`).

```bash
python3 -m venv .venv
. .venv/bin/activate
pip install markdown==3.4.1

python3 md_browser.py passwd --username admin
python3 md_browser.py serve --root /path/to/your/markdown --bind 127.0.0.1 --port 8101
```

The default configuration is stored in `~/.config/md-browser/config.json`; the index is cached in `~/.cache/md-browser/`. Environment variables `MDB_CONFIG`, `MDB_ROOT`, `MDB_CACHE_DIR`, `MDB_BIND` and `MDB_PORT` are supported as well.

## Reverse proxy and HTTPS

The app is served under `/` and works behind a reverse proxy without path rewrites. Forward the host to the published port (default `8101`). Set `X-Forwarded-Proto: https` on the proxy or set `"secure_cookie": true` in `config.json` so the session cookie receives the `Secure` flag. Use HTTPS when exposing the app beyond a trusted local network.

## Security notes

- **Read-only:** no write, delete, rename or upload endpoints; the document folder is mounted read-only.
- **Login:** username/password with a scrypt password hash; sessions use HMAC-signed cookies (`HttpOnly`, `SameSite=Lax`, 30 days).
- **Rate limiting:** 8 failed login attempts per 10 minutes and IP, then HTTP 429.
- **Path protection:** files must be inside the configured root; `..` segments, hidden paths (except explicitly allowed dotfiles such as `.env.example`) and symlinks escaping the root are rejected. Dependency/build folders (`.git`, `node_modules`, `vendor`, `coverage`, `target`, `build`, `dist`, virtual environments) are skipped.
- **File viewer:** only text/config extensions are readable, maximum 1 MB per file; binary files and `.env` are rejected.
- **Container:** runs as non-root user `mdb` (UID/GID 1000) with a read-only document mount.
- **Content trust:** rendered Markdown may contain user-provided HTML; only `script`, `iframe`, `object`, `embed` and dangerous URL schemes are stripped. Only put trusted Markdown files in the served folder.

## Limitations

- Search covers Markdown files only (SQLite FTS5).
- Other files are viewable through relative links or the optional file toggle, but are not full-text indexed.
- No editing, upload or file management.
- No syntax highlighting or Mermaid rendering.

## License

Licensed under the **PolyForm Noncommercial License 1.0.0** – free to use, modify and share for noncommercial purposes. Commercial use is not permitted. See [`LICENSE`](LICENSE) and <https://polyformproject.org/licenses/noncommercial/1.0.0>.

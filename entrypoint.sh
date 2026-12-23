#!/bin/sh
# Container-Einstieg: legt beim ersten Start bei Bedarf den Benutzer aus der Umgebung an
# und startet danach den Markdown-Browser.
set -eu

: "${MDB_CONFIG:=/config/config.json}"
export MDB_CONFIG

if [ "${1:-}" = "passwd" ]; then
    exec python3 /app/md_browser.py "$@"
fi

if [ ! -f "$MDB_CONFIG" ]; then
    password=""
    if [ -n "${MDB_PASSWORD_FILE:-}" ]; then
        if [ ! -r "$MDB_PASSWORD_FILE" ]; then
            echo "MDB_PASSWORD_FILE ist nicht lesbar: $MDB_PASSWORD_FILE" >&2
            exit 1
        fi
        IFS= read -r password < "$MDB_PASSWORD_FILE" || true
    elif [ -n "${MDB_PASSWORD:-}" ]; then
        password="$MDB_PASSWORD"
    fi

    if [ -n "${MDB_USERNAME:-}" ] && [ -n "$password" ]; then
        printf '%s\n' "$password" | python3 /app/md_browser.py passwd \
            --username "$MDB_USERNAME" --password-stdin
    else
        echo "Kein Benutzer angelegt: $MDB_CONFIG fehlt." >&2
        echo "Entweder MDB_USERNAME und MDB_PASSWORD (oder MDB_PASSWORD_FILE) setzen" >&2
        echo "oder interaktiv anlegen: docker compose run --rm md-browser passwd --username admin" >&2
        exit 1
    fi
    unset password
    unset MDB_PASSWORD || true
fi

exec python3 /app/md_browser.py "$@"

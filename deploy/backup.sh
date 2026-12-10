#!/usr/bin/env bash
# Back up Agent Zaaheen: the database and the app data (with the vault master key), in one encrypted file.
#
#   ./backup.sh /path/to/a/folder
#
# age asks you for a passphrase (twice). It is never saved anywhere: keep it in a password manager.
# Without it the backup cannot be opened by anyone, us included. An empty answer makes age invent a
# strong one and show it once.

WHO=backup
# shellcheck source=common.sh
. "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

dest=${1:-}
[ -n "$dest" ] || fail "say which folder to keep the backup in, for example: ./backup.sh /mnt/usb/agentzaaheen"
[ -d "$dest" ] || fail "the folder '$dest' does not exist. Make it first (best on a disk that is not this computer's)."
[ -t 0 ] || fail "run this in a terminal: age asks you to type the backup passphrase."

need_docker
need_env
[ -n "$(compose ps -q --status running app)" ] || fail "Agent Zaaheen is not running. Start it with ./install.sh, then run this again."

stamp=$(date -u +%Y-%m-%d-%H%M%S)
target="$dest/agentzaaheen-backup-$stamp.age"
[ ! -e "$target" ] || fail "'$target' is already there; wait a second and run this again."

cleanup() { compose exec -T app python -m tools.bundle_backup clean >/dev/null 2>&1 || true; }
trap cleanup EXIT

compose exec -T app python -m tools.bundle_backup clean
say "copying the database (pg_dump, inside the database container)..."
compose exec -T --user 10001:10001 db pg_dump -U postgres -d agentzaaheen -Fc -f /backup-work/db.dump ||
	fail "the database could not be copied. Nothing was saved."
# The database's version (its latest applied migration) goes in the backup, so a restore can check it.
schema=$(compose exec -T db psql -U postgres -d agentzaaheen -tAq \
	-c "SELECT max(version) FROM agentzaaheen.schema_migrations;" 2>/dev/null | tr -d '[:space:]') || schema=
[ -n "$schema" ] || fail "the database's version could not be read. Nothing was saved."
compose exec app python -m tools.bundle_backup pack --schema "$schema" || fail "the backup was not sealed. Nothing was saved."
compose cp app:/backup-work/backup.age "$target" || fail "the backup could not be copied to '$dest'."
[ -s "$target" ] || fail "the backup file in '$dest' is empty; it was not saved."

size=$(wc -c <"$target" | tr -d ' ')
say "saved $target ($size bytes)."
say "Keep the passphrase safe: without it this backup cannot be opened. Keep a copy off this computer."

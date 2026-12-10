#!/usr/bin/env bash
# Restore Agent Zaaheen from a backup made by backup.sh. Everything in this install is replaced.
#
#   ./restore.sh /path/to/agentzaaheen-backup-....age
#   ./restore.sh /path/to/agentzaaheen-backup-....age --identity /path/to/private-key.txt
#
# On a new computer: run ./install.sh first (it starts an empty Agent Zaaheen), then this.
# A backup locked with a passphrase: age asks for it. One locked to a public key (nightly backups): give
# the private key file with --identity. It is read once and handed to age through a pipe; it is never
# copied onto this box. To keep it off the disk here too, read it straight from a password manager,
# for example: --identity <(your-password-manager-command)

WHO=restore
# shellcheck source=common.sh
. "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

archive=${1:-}
identity=
if [ $# -gt 0 ]; then shift; fi
while [ $# -gt 0 ]; do
	case "$1" in
	--identity)
		[ $# -ge 2 ] || fail "--identity needs the private key file after it."
		identity=$2
		shift 2
		;;
	*) fail "unknown option '$1'. Use: ./restore.sh BACKUP-FILE [--identity PRIVATE-KEY-FILE]" ;;
	esac
done
[ -n "$archive" ] || fail "say which backup file to restore, for example: ./restore.sh /mnt/usb/agentzaaheen-backup-2026-01-01-120000.age"
[ -f "$archive" ] || fail "there is no file '$archive'."
if [ -n "$identity" ]; then
	[ -r "$identity" ] || fail "the private key file '$identity' cannot be read."
else
	[ -t 0 ] || fail "run this in a terminal: age asks you to type the backup passphrase (or give the private key with --identity)."
fi

need_docker
need_env
[ -n "$(compose ps -q --status running app)" ] || fail "Agent Zaaheen is not running. Run ./install.sh first, then this again."

say "this REPLACES everything in this install (projects, settings, passkeys, connected keys) with the backup."
if [ "${AGENTZAAHEEN_YES:-}" != "1" ]; then
	printf '%s: type RESTORE to go on: ' "$WHO"
	read -r answer || answer=
	[ "$answer" = "RESTORE" ] || fail "stopped; nothing was changed."
fi

cleanup() { compose run --rm --no-deps -T app python -m tools.bundle_backup clean >/dev/null 2>&1 || true; }

compose exec -T app python -m tools.bundle_backup clean
compose exec -T app python -m tools.bundle_backup take-backup <"$archive" || fail "the backup file could not be read in. Nothing was changed."
if [ -n "$identity" ]; then
	opened() { compose exec -T app python -m tools.bundle_backup unpack --identity-stdin <"$identity"; }
else
	opened() { compose exec app python -m tools.bundle_backup unpack; } # age asks for the passphrase
fi
opened || {
	cleanup
	fail "the backup was not opened or not accepted (the line above says why). Nothing was changed."
}
trap cleanup EXIT

say "stopping Agent Zaaheen while its data is replaced..."
compose stop app
say "replacing the database with the backup's (pg_restore, inside the database container)..."
compose exec -T db psql -U postgres -d postgres -v ON_ERROR_STOP=1 -q \
	-c "DROP DATABASE IF EXISTS agentzaaheen WITH (FORCE);"
compose exec -T --user 10001:10001 db pg_restore -U postgres -d postgres --create --exit-on-error \
	/backup-work/restore/db.dump ||
	fail "the database could not be restored. Your backup file is unchanged: run this again with it."
say "putting back the app data and its vault master key..."
compose run --rm --no-deps -T app python -m tools.bundle_backup put-data ||
	fail "the app data could not be put back. Your backup file is unchanged: run this again with it."

compose up -d app
if ! wait_healthy; then
	explain_unhealthy
	exit 1
fi
if profile_on tunnel; then
	# cloudflared reads its token only when it starts: restarted now, it finds none (a restored copy is in
	# standby) and waits, so this box can never take visitors from the live one. Go live hands it the token.
	say "restarting the Cloudflare Tunnel so it lets go: it waits, held, until Go live on the page."
	compose restart tunnel || say "NOTE: the tunnel could not be restarted; run: docker compose restart tunnel"
else
	say "if the old box ran the Cloudflare Tunnel, the backup brought its token: ./install.sh --tunnel turns it on here (held until Go live)."
fi
say "restored. Agent Zaaheen is running at $(page_address); sign in with a passkey from the backup."
say "it starts in standby: it reads no mailbox and sends nothing. When this copy should take over, switch the old one off, then press Go live on the dashboard (the owner's passkey)."

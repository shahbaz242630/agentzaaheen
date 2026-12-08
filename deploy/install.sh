#!/usr/bin/env bash
# Install (or start again) Agent Zaaheen on this Linux or macOS computer (ADR-044). Safe to run again:
# an existing .env, its passwords and every saved setting are kept.
#
#   ./install.sh
#
# Optional, only for the first run: AGENTZAAHEEN_PORT=9000 ./install.sh uses another port.

WHO=install
# shellcheck source=common.sh
. "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

need_docker
say "Docker and Docker Compose are ready."

if [ -f "$BUNDLE_DIR/.env" ]; then
	say "found the settings file .env from an earlier install; keeping it and its passwords."
else
	port=${AGENTZAAHEEN_PORT:-8765}
	case "$port" in
	'' | *[!0-9]*) fail "AGENTZAAHEEN_PORT must be a number between 1024 and 65535, not '$port'." ;;
	esac
	[ "$port" -ge 1024 ] && [ "$port" -le 65535 ] || fail "AGENTZAAHEEN_PORT must be between 1024 and 65535, not $port."
	# 32 random bytes from the system, written as hex: no character needs quoting anywhere.
	password=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
	[ "${#password}" -eq 64 ] || fail "could not make a random password (no /dev/urandom?)."
	(
		umask 077 # only this user may read the file
		cat >"$BUNDLE_DIR/.env.new" <<EOF
# Agent Zaaheen's settings, written by install.sh. Keep this file private; it is never committed.
COMPOSE_PROJECT_NAME=${COMPOSE_PROJECT_NAME:-agentzaaheen}
# The database password, made at random for this install. Changing it here breaks the database.
AGENTZAAHEEN_DB_PASSWORD=$password
# The page: http://localhost:PORT, on this computer only (127.0.0.1).
AGENTZAAHEEN_PORT=$port
AGENTZAAHEEN_BIND=127.0.0.1
# 1 = print a one-time code for setting up a passkey (lost passkeys, or a page not on 127.0.0.1).
AGENTZAAHEEN_RECOVER_OWNER=0
EOF
	)
	mv "$BUNDLE_DIR/.env.new" "$BUNDLE_DIR/.env"
	say "wrote the settings file .env with a new random database password (only you can read it)."
fi

say "starting Agent Zaaheen (the first time, Docker builds it first: this can take 5 to 15 minutes)..."
compose up -d
if ! wait_healthy; then
	explain_unhealthy
	exit 1
fi

address=$(page_address)
say "Agent Zaaheen is running. Open $address in a browser on this computer."
say "The first time, the page asks you to set up your passkey (Windows Hello, Touch ID or a security key)."
say "Make a backup now and then: ./backup.sh /path/to/a/folder (see README.md)."

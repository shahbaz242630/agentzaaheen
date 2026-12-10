#!/usr/bin/env bash
# Install (or start again) Agent Zaaheen on this Linux or macOS computer (ADR-044). Safe to run again:
# an existing .env, the database secret (secrets/db_password) and every saved setting are kept.
#
#   ./install.sh
#
# Optional, only for the first run: AGENTZAAHEEN_PORT=9000 ./install.sh uses another port.
#
# Cloudflare Tunnel (optional; README.md, "Cloudflare Tunnel"), at any run:
#   ./install.sh --tunnel-token-stdin   save the tunnel's token (pasted, or piped in) and turn the tunnel on
#   ./install.sh --tunnel               turn the tunnel on with the token already saved (one a restore brought)
#   ./install.sh --no-tunnel            turn the tunnel off (the saved token is kept)
# The token is read from standard input only, never from the command line, and never shown or logged.

WHO=install
# shellcheck source=common.sh
. "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

tunnel=
token_in=0
for arg in "$@"; do
	case "$arg" in
	--tunnel-token-stdin) token_in=1 tunnel=on ;;
	--tunnel) tunnel=on ;;
	--no-tunnel) tunnel=off ;;
	*) fail "unknown option '$arg'. Use --tunnel-token-stdin, --tunnel or --no-tunnel (or nothing)." ;;
	esac
done
token=
if [ "$token_in" -eq 1 ]; then
	# Read first, before anything else could use standard input. Not echoed when typed or pasted.
	if [ -t 0 ]; then
		printf '%s: paste the tunnel token (it starts with eyJ; it is not shown), then press Enter: ' "$WHO"
		IFS= read -rs token || true
		printf '\n'
	else
		IFS= read -r token || true
	fi
	[ -n "$token" ] || fail "no tunnel token was given on standard input. Nothing was changed."
fi

need_docker
say "Docker and Docker Compose are ready."

# The database password lives in secrets/db_password, a Docker Compose secret (a file, never an
# environment variable). Its folder is this user's only. The file itself must stay readable inside the
# containers, which run as their own users, so it is not limited further than its folder.
secret_dir="$BUNDLE_DIR/secrets"
secret_file="$secret_dir/db_password"
mkdir -p "$secret_dir"
chmod 700 "$secret_dir"
legacy=$(setting AGENTZAAHEEN_DB_PASSWORD)

if [ -s "$secret_file" ]; then
	say "found the database secret from an earlier install (secrets/db_password); keeping it."
else
	if [ -n "$legacy" ]; then
		value=$legacy
		say "moving the database password from .env (an older install) into secrets/db_password."
	else
		# 32 random bytes from the system, written as hex: no character needs quoting anywhere.
		value=$(od -An -N32 -tx1 /dev/urandom | tr -d ' \n')
		[ "${#value}" -eq 64 ] || fail "could not make a random database secret (no /dev/urandom?)."
		say "made a new random database secret in secrets/db_password (its folder is yours only)."
	fi
	printf '%s' "$value" >"$secret_file.new"
	unset value
	chmod 644 "$secret_file.new"
	mv "$secret_file.new" "$secret_file"
fi

if [ -n "$legacy" ]; then
	# Older installs kept it in .env; from now on only the secret file has it.
	(
		umask 077
		grep -v -e '^AGENTZAAHEEN_DB_PASSWORD=' -e '^# The database password' "$BUNDLE_DIR/.env" >"$BUNDLE_DIR/.env.new" || true
	)
	mv "$BUNDLE_DIR/.env.new" "$BUNDLE_DIR/.env"
	say "removed the database password from .env; it is only in secrets/db_password now."
fi
unset legacy

if [ -f "$BUNDLE_DIR/.env" ]; then
	say "found the settings file .env from an earlier install; keeping it."
else
	port=${AGENTZAAHEEN_PORT:-8765}
	case "$port" in
	'' | *[!0-9]*) fail "AGENTZAAHEEN_PORT must be a number between 1024 and 65535, not '$port'." ;;
	esac
	if [ "$port" -lt 1024 ] || [ "$port" -gt 65535 ]; then
		fail "AGENTZAAHEEN_PORT must be between 1024 and 65535, not $port."
	fi
	image=${AGENTZAAHEEN_IMAGE:-}
	case "$image" in
	*[!A-Za-z0-9._:/@-]*) fail "AGENTZAAHEEN_IMAGE must be an image name such as ghcr.io/owner/agentzaaheen:1.2.3, not '$image'." ;;
	esac
	(
		umask 077 # only this user may read the file
		cat >"$BUNDLE_DIR/.env.new" <<EOF
# Agent Zaaheen's settings, written by install.sh. Keep this file private; it is never committed.
# (The database password is not here: it is in secrets/db_password.)
COMPOSE_PROJECT_NAME=${COMPOSE_PROJECT_NAME:-agentzaaheen}
# The page: http://localhost:PORT, on this computer only (127.0.0.1).
AGENTZAAHEEN_PORT=$port
AGENTZAAHEEN_BIND=127.0.0.1
# 1 = print a one-time code for setting up a passkey (lost passkeys, or a page not on 127.0.0.1).
AGENTZAAHEEN_RECOVER_OWNER=0
# 1 = alerts and the morning briefing may go to the phone (off until you turn it on; see README.md).
AGENTZAAHEEN_SEND=0
# Which Agent Zaaheen to run: empty = build it from the code in this folder; or a ready-made, signed
# image such as ghcr.io/OWNER/agentzaaheen:1.2.3 (see README.md, "Ready-made images").
AGENTZAAHEEN_IMAGE=$image
# 1 = refuse a ready-made image whose signature cannot be checked (needs cosign installed).
AGENTZAAHEEN_REQUIRE_SIGNATURE=0
EOF
	)
	mv "$BUNDLE_DIR/.env.new" "$BUNDLE_DIR/.env"
	say "wrote the settings file .env (only you can read it)."
fi

case "$tunnel" in
on)
	set_profile tunnel on
	say "the Cloudflare Tunnel is on (COMPOSE_PROFILES in .env); only a live copy hands it its token."
	;;
off)
	set_profile tunnel off
	say "the Cloudflare Tunnel is off (COMPOSE_PROFILES in .env); its saved token is kept."
	compose --profile tunnel rm --stop --force tunnel >/dev/null 2>&1 || true
	;;
esac

image=$(setting AGENTZAAHEEN_IMAGE)
current="$(project)-app:current"
if [ -z "$image" ]; then
	say "AGENTZAAHEEN_IMAGE in .env is empty, so Agent Zaaheen is built from the code in this folder."
	say "starting Agent Zaaheen (the first time, Docker builds it first: this can take 5 to 15 minutes)..."
elif docker image inspect "$current" >/dev/null 2>&1; then
	say "using the version already on this computer ($current); ./update.sh gets a newer one."
else
	use_release_image "$image" "$current"
	say "starting Agent Zaaheen..."
fi
compose up -d
if ! wait_healthy; then
	explain_unhealthy
	exit 1
fi

if [ -n "$token" ]; then
	# Through a pipe from the shell itself (printf is built in), so the token is never on a command line.
	printf '%s\n' "$token" | compose exec -T app python -m tools.bundle_tunnel set ||
		fail "the tunnel token was not saved (the line above says why). Agent Zaaheen itself is running."
fi
unset token
if profile_on tunnel; then
	port=$(setting AGENTZAAHEEN_PORT)
	say "Cloudflare Tunnel: in Cloudflare (Zero Trust, Networks, Tunnels, this tunnel, Public hostnames), each address must point to the service http://app:${port:-8765}. Then save that https address as the site address on the page."
fi

address=$(page_address)
say "Agent Zaaheen is running. Open $address in a browser on this computer."
say "The first time, the page asks you to set up your passkey (Windows Hello, Touch ID or a security key)."
say "Make a backup now and then: ./backup.sh /path/to/a/folder (see README.md)."

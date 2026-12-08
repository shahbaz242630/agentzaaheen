# Shared by install.sh, update.sh, backup.sh and restore.sh (ADR-044). Not run on its own.
# shellcheck shell=bash

set -euo pipefail

BUNDLE_DIR=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
HEALTH_WAIT_S=${AGENTZAAHEEN_HEALTH_WAIT_S:-300}
WHO=${WHO:-bundle}

say() { printf '%s: %s\n' "$WHO" "$*"; }
fail() {
	printf '%s: %s\n' "$WHO" "$*" >&2
	exit 1
}

# Docker and Compose v2 must be there and running before anything else.
need_docker() {
	command -v docker >/dev/null 2>&1 ||
		fail "Docker is not installed. Install Docker Engine (Linux) or Docker Desktop (macOS) from https://docs.docker.com/get-docker/ and run this again."
	docker info >/dev/null 2>&1 ||
		fail "Docker is installed but not running, or this user may not use it. Start Docker (or add this user to the docker group) and run this again."
	docker compose version >/dev/null 2>&1 ||
		fail "Docker Compose v2 ('docker compose') is missing. Install the Compose plugin from https://docs.docker.com/compose/install/ and run this again."
}

# Every compose command runs against this folder's compose.yaml and .env.
compose() { docker compose --project-directory "$BUNDLE_DIR" -f "$BUNDLE_DIR/compose.yaml" "$@"; }

# One value from .env ("" when it is not there).
setting() {
	[ -f "$BUNDLE_DIR/.env" ] || return 0
	sed -n "s/^$1=//p" "$BUNDLE_DIR/.env" | tail -n 1
}

need_env() {
	[ -f "$BUNDLE_DIR/.env" ] || fail "there is no .env next to compose.yaml, so Agent Zaaheen is not installed here. Run ./install.sh first."
	[ -s "$BUNDLE_DIR/secrets/db_password" ] ||
		fail "there is no database secret (secrets/db_password). Run ./install.sh: it makes one, or moves it out of an older .env."
}

project() {
	local name
	name=$(setting COMPOSE_PROJECT_NAME)
	printf '%s' "${name:-agentzaaheen}"
}

page_address() {
	local port
	port=$(setting AGENTZAAHEEN_PORT)
	printf 'http://localhost:%s' "${port:-8765}"
}

# Wait until the app says it is healthy; 0 when it is, 1 when it is not after HEALTH_WAIT_S, or as soon
# as it has crashed and restarted twice (a version that cannot start never becomes healthy).
wait_healthy() {
	local id status restarts first waited=0
	id=$(compose ps -q app)
	[ -n "$id" ] || return 1
	first=$(docker inspect --format '{{.RestartCount}}' "$id" 2>/dev/null || printf '0')
	say "waiting for Agent Zaaheen to start (database set-up and updates run first; up to $((HEALTH_WAIT_S / 60)) minutes)..."
	while [ "$waited" -lt "$HEALTH_WAIT_S" ]; do
		status=$(docker inspect --format '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$id" 2>/dev/null || printf 'gone')
		case "$status" in
		healthy) return 0 ;;
		unhealthy | gone) return 1 ;;
		esac
		restarts=$(docker inspect --format '{{.RestartCount}}' "$id" 2>/dev/null || printf '0')
		if [ $((restarts - first)) -ge 2 ]; then
			say "it stopped and restarted $((restarts - first)) times while starting."
			return 1
		fi
		sleep 3
		waited=$((waited + 3))
	done
	return 1
}

# The plain-English way out when the app does not start.
explain_unhealthy() {
	say "Agent Zaaheen did not start. Its last log lines say why:"
	compose logs --tail 30 app || true
	say "Fix what they say (or ask for help with them), then run this again."
}

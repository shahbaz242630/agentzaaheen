# Shared by install.sh, update.sh, backup.sh, restore.sh and test-restore.sh (ADR-044). Not run on its own.
# shellcheck shell=bash

set -euo pipefail

BUNDLE_DIR=$(CDPATH='' cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
HEALTH_WAIT_S=${AGENTZAAHEEN_HEALTH_WAIT_S:-300}
WHO=${WHO:-bundle}

# LOG_FILE (set by backup.sh and test-restore.sh): every line is also kept there, with the time, so a
# backup that ran at night without a person can be read about in the morning.
log_line() {
	[ -z "${LOG_FILE:-}" ] || printf '%s %s: %s\n' "$(date -u +%Y-%m-%dT%H:%M:%SZ)" "$WHO" "$1" >>"$LOG_FILE" 2>/dev/null || true
}
say() {
	printf '%s: %s\n' "$WHO" "$*"
	log_line "$*"
}
fail() {
	printf '%s: %s\n' "$WHO" "$*" >&2
	log_line "$*"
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

# Every compose command runs against this folder's compose.yaml and .env. AGENTZAAHEEN_TEST_COPY (set
# only by test-restore.sh) names a throwaway copy's own Compose project: "-p" beats every other way of
# naming one, so a test restore can never touch the live install's database or app data.
compose() {
	if [ -n "${AGENTZAAHEEN_TEST_COPY:-}" ]; then
		docker compose -p "$AGENTZAAHEEN_TEST_COPY" --project-directory "$BUNDLE_DIR" -f "$BUNDLE_DIR/compose.yaml" "$@"
	else
		docker compose --project-directory "$BUNDLE_DIR" -f "$BUNDLE_DIR/compose.yaml" "$@"
	fi
}

# One value from .env ("" when it is not there).
setting() {
	[ -f "$BUNDLE_DIR/.env" ] || return 0
	sed -n "s/^$1=//p" "$BUNDLE_DIR/.env" | tail -n 1
}

# Turn one Compose profile ($1) on or off ($2) in .env's COMPOSE_PROFILES, keeping the others as they are.
# Docker Compose reads COMPOSE_PROFILES from .env, so every later "docker compose up" follows it.
set_profile() {
	local now kept='' p list
	now=$(setting COMPOSE_PROFILES)
	IFS=, read -ra list <<<"$now"
	for p in "${list[@]}"; do
		[ -z "$p" ] || [ "$p" = "$1" ] || kept="${kept:+$kept,}$p"
	done
	[ "$2" = off ] || kept="${kept:+$kept,}$1"
	(
		umask 077 # only this user may read the file
		grep -v '^COMPOSE_PROFILES=' "$BUNDLE_DIR/.env" >"$BUNDLE_DIR/.env.new" || true
		printf 'COMPOSE_PROFILES=%s\n' "$kept" >>"$BUNDLE_DIR/.env.new"
	)
	mv "$BUNDLE_DIR/.env.new" "$BUNDLE_DIR/.env"
}

# Whether the Compose profile $1 is on in .env.
profile_on() {
	case ",$(setting COMPOSE_PROFILES)," in
	*",$1,"*) return 0 ;;
	esac
	return 1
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
	[ -z "${AGENTZAAHEEN_TEST_COPY:-}" ] || port=${AGENTZAAHEEN_PORT:-$port} # a test copy has its own port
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

# ---- Ready-made images (ADR-044 slice 2) ----
# AGENTZAAHEEN_IMAGE in .env names a ready-made image (ghcr.io/OWNER/NAME:1.2.3 or ...@sha256:...);
# empty means "build it from this folder's code". The app always runs the local tag <project>-app:current.

SIGNER_ISSUER=https://token.actions.githubusercontent.com
COSIGN_HELP=https://docs.sigstore.dev/cosign/system_config/installation/

# The repository part of an image name: no tag, no digest (ghcr.io/owner/name:1.2.3 -> ghcr.io/owner/name).
image_repo() {
	local ref=${1%%@*} last
	last=${ref##*/}
	case "$last" in
	*:*) ref=${ref%:*} ;;
	esac
	printf '%s' "$ref"
}

# Who must have signed an image, as a pattern for cosign: AGENTZAAHEEN_IMAGE_SIGNER from .env, else the
# release workflow (.github/workflows/images.yml, on a v-tag) of the GitHub repository the image is
# named after (ghcr.io/OWNER/NAME). Returns 1 when neither applies.
image_signer() {
	local repo=$1 signer path
	signer=$(setting AGENTZAAHEEN_IMAGE_SIGNER)
	if [ -n "$signer" ]; then
		printf '%s' "$signer"
		return 0
	fi
	case "$repo" in
	ghcr.io/*/*/*) return 1 ;;
	ghcr.io/?*/?*) path=${repo#ghcr.io/} ;;
	*) return 1 ;;
	esac
	# (?i): the image name is lower case, the repository's own name may not be.
	printf '(?i)^https://github\\.com/%s/\\.github/workflows/images\\.yml@refs/tags/v[0-9]' "${path//./\\.}"
}

# Download the image named $1, check who signed it (when cosign is installed), and tag that exact
# digest as $2 (this install's "current" version). Says what it did and why. Stops before tagging,
# so what runs now is unchanged, when the download or a signature check fails.
use_release_image() {
	local ref=$1 tag=$2 repo pinned signer out
	repo=$(image_repo "$ref")
	say "downloading the ready-made image $ref (named by AGENTZAAHEEN_IMAGE in .env)..."
	docker pull --quiet "$ref" >/dev/null ||
		fail "could not download $ref. Check the name in .env (AGENTZAAHEEN_IMAGE) and the internet connection. Nothing that runs was changed."
	case "$ref" in
	*@sha256:*) pinned="$repo@${ref##*@}" ;;
	*) pinned=$(docker image inspect --format '{{range .RepoDigests}}{{println .}}{{end}}' "$ref" | grep -F "$repo@sha256:" | head -n 1 || true) ;;
	esac
	[ -n "$pinned" ] || fail "downloaded $ref but Docker did not give its digest, so it cannot be pinned. Nothing that runs was changed."
	if ! command -v cosign >/dev/null 2>&1; then
		[ "$(setting AGENTZAAHEEN_REQUIRE_SIGNATURE)" != 1 ] ||
			fail "AGENTZAAHEEN_REQUIRE_SIGNATURE=1 in .env, but cosign is not installed, so the signature cannot be checked. Install cosign ($COSIGN_HELP) and run this again. Nothing that runs was changed."
		say "NOTE: cosign is not installed, so this image's signature was NOT checked. To have it checked every time, install cosign: $COSIGN_HELP"
	elif ! signer=$(image_signer "$repo"); then
		[ "$(setting AGENTZAAHEEN_REQUIRE_SIGNATURE)" != 1 ] ||
			fail "AGENTZAAHEEN_REQUIRE_SIGNATURE=1 in .env, but nobody is named to have signed $repo. Set AGENTZAAHEEN_IMAGE_SIGNER in .env (see README.md). Nothing that runs was changed."
		say "NOTE: $repo is not a ghcr.io/OWNER/NAME image, so it is not known who should have signed it, and its signature was NOT checked. Set AGENTZAAHEEN_IMAGE_SIGNER in .env to have it checked."
	else
		say "checking the image's signature with cosign (it must come from $signer)..."
		if out=$(cosign verify --certificate-oidc-issuer "$SIGNER_ISSUER" --certificate-identity-regexp "$signer" "$pinned" 2>&1); then
			say "the signature is good: this image was built and signed by that release workflow, and nobody has changed it since."
		else
			printf '%s\n' "$out" | tail -n 5 >&2
			fail "the image's signature did NOT check out, so it was not used: it may not come from that release workflow, or it was changed. What runs now is unchanged. ($pinned)"
		fi
	fi
	docker image tag "$pinned" "$tag" || fail "could not tag $pinned as $tag. Nothing that runs was changed."
	say "this install now uses $pinned (pinned by its digest, so it cannot change underneath)."
}

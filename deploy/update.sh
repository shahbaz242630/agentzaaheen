#!/usr/bin/env bash
# Update Agent Zaaheen to the newest code, and go back to the version before if it does not start.
#
#   ./update.sh             get the newest code (git pull), rebuild, start, check
#   ./update.sh --no-pull   rebuild from the code already in this folder (a release you unpacked)
#   ./update.sh --dry-run   only say what would be done
#
# With AGENTZAAHEEN_IMAGE set in .env, it downloads that ready-made image instead (no git, no build),
# checks its cosign signature when cosign is installed, and pins it by digest.
#
# Database updates (migrations) run when the new version starts. Make a backup first (./backup.sh):
# going back to the version before restores its program, not a database the new version changed.

WHO=update
# shellcheck source=common.sh
. "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

pull=1
dry=0
for arg in "$@"; do
	case "$arg" in
	--no-pull) pull=0 ;;
	--dry-run) dry=1 ;;
	*) fail "unknown option '$arg'. Use --no-pull or --dry-run." ;;
	esac
done

run() {
	if [ "$dry" -eq 1 ]; then
		say "(dry run) would run: $*"
	else
		"$@"
	fi
}

need_docker
need_env
image="$(project)-app"
repo=$(dirname -- "$BUNDLE_DIR")
release=$(setting AGENTZAAHEEN_IMAGE)

if [ -n "$release" ]; then
	say "AGENTZAAHEEN_IMAGE in .env names a ready-made image, so the update downloads it instead of code."
elif [ "$pull" -eq 1 ]; then
	if git -C "$repo" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
		say "getting the newest code (git pull, fast-forward only)..."
		run git -C "$repo" pull --ff-only || fail "git could not update the code (local changes?). Nothing else was changed."
	else
		say "this folder is not a git copy, so no code was downloaded; building from the code that is here."
	fi
fi

previous=0
if docker image inspect "$image:current" >/dev/null 2>&1; then
	say "keeping the version that runs now as $image:previous, to go back to if needed."
	run docker image tag "$image:current" "$image:previous"
	previous=1
fi

if [ -n "$release" ]; then
	if [ "$dry" -eq 1 ]; then
		say "(dry run) would download $release, check its signature with cosign (when installed) and tag it as $image:current"
	else
		use_release_image "$release" "$image:current"
	fi
	if [ "$previous" -eq 1 ] && [ "$dry" -eq 0 ] &&
		[ "$(docker image inspect --format '{{.Id}}' "$image:current")" = "$(docker image inspect --format '{{.Id}}' "$image:previous")" ]; then
		say "that is the version that runs now, so there is nothing new to start."
	fi
else
	say "building the new version (this can take several minutes)..."
	run compose build app
fi
if profile_on tunnel; then
	say "the Cloudflare Tunnel is on (COMPOSE_PROFILES in .env): it keeps running; a newer pinned cloudflared in compose.yaml is downloaded and started too."
fi
say "starting the new version..."
run compose up -d --no-build

if [ "$dry" -eq 1 ]; then
	say "(dry run) would then wait for it to be healthy; if not, would run:"
	say "(dry run)   docker image tag $image:previous $image:current"
	say "(dry run)   docker compose up -d --no-build --force-recreate app"
	exit 0
fi

if wait_healthy; then
	say "updated. Agent Zaaheen is running at $(page_address)."
	exit 0
fi

say "the new version did not start (its health check failed)."
compose logs --tail 30 app || true
if [ "$previous" -eq 0 ]; then
	fail "there is no earlier version on this computer to go back to. Fix what the log lines say, then run this again."
fi
say "going back to the version that ran before..."
docker image tag "$image:previous" "$image:current"
compose up -d --no-build --force-recreate app
if wait_healthy; then
	fail "went back to the version before; it is running at $(page_address). The update was not applied: send the log lines above to whoever supports you."
fi
explain_unhealthy
fail "the version before did not start either. If the new version changed the database, restore your last backup (./restore.sh)."

#!/usr/bin/env bash
# Prove a backup really restores (ADR-047 slice 4): restore it into a throwaway copy of Agent Zaaheen,
# in standby, check it, then remove the copy. The live install is never touched.
#
#   ./test-restore.sh /path/to/backup-folder                      the newest backup in the folder
#   ./test-restore.sh /path/to/agentzaaheen-backup-....age        that backup
#   ... --identity /path/to/private-key.txt                       for a backup locked to a public key
#
# Run it once a month (README, "Nightly backups"). It needs the private key (or the passphrase), which
# is never kept on the box, so a person runs it: pass the key as for restore.sh, best straight from a
# password manager: --identity <(your-password-manager-command).
#
# The throwaway copy is its own Compose project ("<project>-restore-test"), with its own database and
# app data, on its own port (AGENTZAAHEEN_TEST_PORT, 8799 by default), always in standby (it reads no
# mailbox and sends nothing). It needs about as much free memory as the live install (2.5 GB at most).
# It is removed at the end, whatever happened.

WHO=test-restore
# shellcheck source=common.sh
. "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

source=${1:-}
[ -n "$source" ] || fail "say which backup (or backup folder) to test, for example: ./test-restore.sh /var/backups/agentzaaheen --identity key.txt"
shift
if [ -d "$source" ]; then
	LOG_FILE="$source/agentzaaheen-backup.log"
	newest=$(cd "$source" && find . -maxdepth 1 -type f -name 'agentzaaheen-backup-*.age' | sed 's|^\./||' | sort | tail -n 1)
	[ -n "$newest" ] || fail "there is no backup (agentzaaheen-backup-*.age) in '$source'."
	archive="$source/$newest"
else
	archive=$source
fi
[ -f "$archive" ] || fail "there is no file '$archive'."

need_docker
need_env
live=$(project)
copy="$live-restore-test"
port=${AGENTZAAHEEN_TEST_PORT:-8799}
live_port=$(setting AGENTZAAHEEN_PORT)
[ "$port" != "${live_port:-8765}" ] || fail "the test copy's port ($port) is the live install's. Set AGENTZAAHEEN_TEST_PORT to a free port and run this again."
image="$live-app:current"
docker image inspect "$image" >/dev/null 2>&1 || fail "there is no Agent Zaaheen image here yet ($image). Run ./install.sh first."

# From here on every compose command (here and in restore.sh) goes to the throwaway copy only.
export AGENTZAAHEEN_TEST_COPY="$copy" COMPOSE_PROJECT_NAME="$copy" AGENTZAAHEEN_PORT="$port"
export AGENTZAAHEEN_BIND=127.0.0.1 AGENTZAAHEEN_STANDBY=1 AGENTZAAHEEN_SEND=0 COMPOSE_PROFILES='' AGENTZAAHEEN_YES=1

passed=0
remove_copy() {
	say "removing the throwaway copy (its database, app data and image tag)..."
	compose down --volumes --remove-orphans >/dev/null 2>&1 || true
	docker image rm "$copy-app:current" >/dev/null 2>&1 || true
	if [ "$passed" != 1 ]; then
		say "test restore FAILED: $archive could not be proven to restore. Why: the lines above. Next: fix that and run this again; until then, do not count on this backup."
	fi
}
trap remove_copy EXIT

say "testing $archive in a throwaway copy ('$copy', port $port, in standby). The live install is not touched."
docker image tag "$image" "$copy-app:current" || fail "could not prepare the throwaway copy's image."
compose up -d --no-build db app || fail "the throwaway copy did not start."
if ! wait_healthy; then
	explain_unhealthy
	fail "the throwaway copy did not start, so the backup was not tested."
fi

"$BUNDLE_DIR/restore.sh" "$archive" "$@" || fail "the restore into the throwaway copy did not work."

say "checking the restored copy..."
compose exec -T app python -m tools.bundle_start --health >/dev/null 2>&1 ||
	fail "the restored copy's page does not answer."
compose exec -T app test -f /data/standby ||
	fail "the restored copy is not in standby (it should always be after a restore)."
restored=$(compose exec -T db psql -U postgres -d agentzaaheen -tAq \
	-c "SELECT max(version) FROM agentzaaheen.schema_migrations;" 2>/dev/null | tr -d '[:space:]') || restored=
[ -n "$restored" ] || fail "the restored database's version could not be read."
# The live install's database version (read only), to compare with: the same app must have brought the
# restored database to the same version.
current=$(docker compose -p "$live" --project-directory "$BUNDLE_DIR" -f "$BUNDLE_DIR/compose.yaml" \
	exec -T db psql -U postgres -d agentzaaheen -tAq -c "SELECT max(version) FROM agentzaaheen.schema_migrations;" \
	2>/dev/null | tr -d '[:space:]') || current=
if [ -n "$current" ] && [ "$restored" != "$current" ]; then
	fail "the restored database is at version $restored, the live one at $current: it was not brought up to date."
fi

passed=1
say "test restore PASSED: $archive opened, restored into a throwaway copy in standby, its page answered and its database is at version $restored${current:+ (the same as the live install)}. Next: nothing; test again next month."

#!/usr/bin/env bash
# Back up Agent Zaaheen: the database and the app data (with the vault master key), in one encrypted file.
#
#   ./backup.sh /path/to/a/folder            make one backup in that folder
#   ./backup.sh /path/to/a/folder --prune    the same, then keep only 7 daily, 4 weekly and 6 monthly
#                                            backups in the folder (what the nightly timer runs)
#
# How it is locked (README, "Nightly backups"):
# - with a public key, when /data/config/backup-recipient.txt holds one (age1...): no passphrase is asked,
#   so a timer can run this at night. Only the private key, kept OFF this box, opens the backup.
# - otherwise age asks you for a passphrase (twice). It is never saved anywhere: keep it in a password
#   manager. An empty answer makes age invent a strong one and show it once.
# When /data/config/offsite.yaml is set up, the backup is also copied off this box (any S3-compatible
# store, such as Cloudflare R2). When /data/config/backup-ping.txt holds a Healthchecks ping URL, the
# backup tells Healthchecks it began, and then that it worked or FAILED, so a failed (or missing) backup
# alerts someone. Every line is also kept in agentzaaheen-backup.log in the folder.

WHO=backup
# shellcheck source=common.sh
. "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"

dest=${1:-}
prune=0
case "${2:-}" in
"") ;;
--prune) prune=1 ;;
*) fail "unknown option '$2'. Use: ./backup.sh /path/to/folder [--prune]" ;;
esac
[ -n "$dest" ] || fail "say which folder to keep the backup in, for example: ./backup.sh /mnt/usb/agentzaaheen"
[ -d "$dest" ] || fail "the folder '$dest' does not exist. Make it first (best on a disk that is not this computer's)."
LOG_FILE="$dest/agentzaaheen-backup.log"
KEEP_LOG_LINES=2000

# Tell Healthchecks (tools/bundle_ping.py, when config/backup-ping.txt is set up): start, success or fail.
# Its lines go to the log; a ping that fails never fails the backup.
alert_ping() {
	local said line
	said=$(compose exec -T app python -m tools.bundle_ping "$1" 2>&1) || true
	while IFS= read -r line; do
		[ -z "$line" ] || say "$line"
	done <<<"$said"
}

saved=0
app_up=0
finish() {
	local status=$?
	compose exec -T app python -m tools.bundle_backup clean >/dev/null 2>&1 || true
	if [ "$saved" != 1 ]; then
		say "backup FAILED: no new backup was saved. Why: the line above. Next: fix that, then run ./backup.sh $dest by hand to see it work."
	fi
	if [ "$app_up" = 1 ]; then
		if [ "$status" = 0 ]; then alert_ping success; else alert_ping fail; fi
	elif [ "$status" != 0 ]; then
		say "the failure could not be sent to an alert ping (Agent Zaaheen was not reached). If one is set up, Healthchecks alerts you by itself when no 'backup ok' arrives in time."
	fi
	if [ -f "$LOG_FILE" ] && [ "$(wc -l <"$LOG_FILE")" -gt $((KEEP_LOG_LINES * 2)) ]; then
		if tail -n "$KEEP_LOG_LINES" "$LOG_FILE" >"$LOG_FILE.new"; then
			mv -f "$LOG_FILE.new" "$LOG_FILE" || true
		fi
	fi
}
trap finish EXIT

need_docker
need_env
[ -n "$(compose ps -q --status running app)" ] || fail "Agent Zaaheen is not running. Start it with ./install.sh, then run this again."
app_up=1
alert_ping start

mode=$(compose exec -T app python -m tools.bundle_backup mode) ||
	fail "the backup settings could not be used (the line above says why). Nothing was saved."
mode=${mode//[[:space:]]/}
if [ "$mode" != key ]; then
	[ -t 0 ] || fail "no one is here to type a passphrase (this ran without a terminal, for example from a timer). For backups without a person, put your age public key in /data/config/backup-recipient.txt (README, 'Nightly backups'). Nothing was saved."
fi

stamp=$(date -u +%Y-%m-%d-%H%M%S)
name="agentzaaheen-backup-$stamp.age"
target="$dest/$name"
[ ! -e "$target" ] || fail "'$target' is already there; wait a second and run this again."

compose exec -T app python -m tools.bundle_backup clean
say "copying the database (pg_dump, inside the database container)..."
compose exec -T --user 10001:10001 db pg_dump -U postgres -d agentzaaheen -Fc -f /backup-work/db.dump ||
	fail "the database could not be copied. Nothing was saved."
# The database's version (its latest applied migration) goes in the backup, so a restore can check it.
schema=$(compose exec -T db psql -U postgres -d agentzaaheen -tAq \
	-c "SELECT max(version) FROM agentzaaheen.schema_migrations;" 2>/dev/null | tr -d '[:space:]') || schema=
[ -n "$schema" ] || fail "the database's version could not be read. Nothing was saved."
if [ "$mode" = key ]; then # no terminal needed: sealed to the public key
	compose exec -T app python -m tools.bundle_backup pack --schema "$schema" || fail "the backup was not sealed. Nothing was saved."
else # age asks for the passphrase in this terminal
	compose exec app python -m tools.bundle_backup pack --schema "$schema" || fail "the backup was not sealed. Nothing was saved."
fi
compose cp app:/backup-work/backup.age "$target" || fail "the backup could not be copied to '$dest'."
[ -s "$target" ] || fail "the backup file in '$dest' is empty; it was not saved."
saved=1

size=$(wc -c <"$target" | tr -d ' ')
if [ "$mode" = key ]; then
	say "backup ok: saved $target ($size bytes), locked to the public key in config/backup-recipient.txt. Only the private key (kept off this box) opens it. Next: nothing to do."
else
	say "backup ok: saved $target ($size bytes), locked with the passphrase just typed. Next: keep the passphrase safe; without it this backup cannot be opened."
fi

# A copy off this box, when one is set up (tools/bundle_offsite.py says what it did, or why not).
offsite_ok=1
offsite=$(compose exec -T app python -m tools.bundle_offsite upload "$name" 2>&1) || offsite_ok=0
while IFS= read -r line; do
	[ -z "$line" ] || say "$line"
done <<<"$offsite"
if [ "$offsite_ok" != 1 ]; then
	say "upload FAILED: the backup is saved in $dest, but no copy left this box tonight. Why: the lines above. Next: fix that; the next backup tries again."
fi

if [ "$prune" = 1 ]; then
	# The names in the folder go to tools/bundle_retention.py (inside the app); it answers which to remove.
	plan=$( (cd "$dest" && find . -maxdepth 1 -type f -name 'agentzaaheen-backup-*.age') | sed 's|^\./||' |
		compose exec -T app python -m tools.bundle_backup prune-plan) ||
		plan="!"
	if [ "$plan" = "!" ]; then
		say "prune skipped: the list of old backups could not be worked out, so nothing was removed. Next: nothing urgent; the next backup tries again."
	else
		gone=()
		while IFS= read -r old; do
			case "$old" in
			agentzaaheen-backup-*.age) ;;
			*) continue ;; # only a backup's own name is ever removed
			esac
			if [ "$old" != "${old##*/}" ] || [ "$old" = "$name" ]; then
				continue # never a path, never tonight's backup
			fi
			if rm -f -- "${dest:?}/$old"; then
				gone+=("$old")
			fi
		done <<<"$plan"
		if [ "${#gone[@]}" -gt 0 ]; then
			say "pruned: removed ${#gone[@]} old backups from $dest, because the rule keeps 7 daily, 4 weekly and 6 monthly: ${gone[*]}. Next: nothing to do."
		else
			say "pruned: nothing to remove from $dest (every backup there is within 7 daily, 4 weekly and 6 monthly)."
		fi
	fi
fi

[ "$offsite_ok" = 1 ] || exit 1

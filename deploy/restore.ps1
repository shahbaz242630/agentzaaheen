# Restore Agent Zaaheen from a backup made by backup.ps1 or backup.sh. Everything in this install is replaced.
#
#   .\restore.ps1 D:\Backups\agentzaaheen-backup-....age
#   .\restore.ps1 D:\Backups\agentzaaheen-backup-....age -Identity E:\private-key.txt
#
# On a new computer: run .\install.ps1 first (it starts an empty Agent Zaaheen), then this.
# A backup locked with a passphrase: age asks for it. One locked to a public key (nightly backups): give
# the private key file with -Identity. It is read once and handed to age through a pipe; it is never
# copied into Agent Zaaheen. Keep that file on a USB stick or in your password manager, not on this disk.

param([string]$Archive, [string]$Identity)

$Who = 'restore'
. (Join-Path $PSScriptRoot 'common.ps1')

if (-not $Archive) { Stop-WithMessage 'say which backup file to restore, for example: .\restore.ps1 D:\Backups\agentzaaheen-backup-2026-01-01-120000.age' }
if (-not (Test-Path -LiteralPath $Archive -PathType Leaf)) { Stop-WithMessage "there is no file '$Archive'." }
if ($Identity) {
    if (-not (Test-Path -LiteralPath $Identity -PathType Leaf)) { Stop-WithMessage "there is no private key file '$Identity'." }
    $Identity = (Resolve-Path -LiteralPath $Identity).Path
} elseif ([Console]::IsInputRedirected) {
    Stop-WithMessage 'run this in a terminal window: age asks you to type the backup passphrase (or give the private key with -Identity).'
}
$Archive = (Resolve-Path -LiteralPath $Archive).Path

Assert-Docker
Assert-Installed
if (-not (Test-AppRunning)) { Stop-WithMessage 'Agent Zaaheen is not running. Run .\install.ps1 first, then this again.' }

Write-Step 'this REPLACES everything in this install (projects, settings, passkeys, connected keys) with the backup.'
if ($env:AGENTZAAHEEN_YES -ne '1') {
    $answer = Read-Host "${Who}: type RESTORE to go on"
    if ($answer -cne 'RESTORE') { Stop-WithMessage 'stopped; nothing was changed.' }
}

$backupStep = @('compose', 'exec', '-T', 'app', 'python', '-m', 'tools.bundle_backup')
function Clear-Work { [void](Test-Program 'docker' @('compose', 'run', '--rm', '--no-deps', '-T', 'app', 'python', '-m', 'tools.bundle_backup', 'clean')) }

[void](Test-Program 'docker' ($backupStep + 'clean'))
# The file goes in through standard input, byte for byte (a file redirect, not a PowerShell pipe).
$send = Start-Process -FilePath 'docker' -ArgumentList ($backupStep + 'take-backup') -RedirectStandardInput $Archive -NoNewWindow -Wait -PassThru
if ($send.ExitCode -ne 0) { Stop-WithMessage 'the backup file could not be read in. Nothing was changed.' }
if ($Identity) {
    # The key goes in through standard input too, and from there to age through a pipe (never a file).
    $open = Start-Process -FilePath 'docker' -ArgumentList ($backupStep + @('unpack', '--identity-stdin')) -RedirectStandardInput $Identity -NoNewWindow -Wait -PassThru
    $opened = ($open.ExitCode -eq 0)
} else {
    $opened = Invoke-Program 'docker' @('compose', 'exec', 'app', 'python', '-m', 'tools.bundle_backup', 'unpack')
}
if (-not $opened) {
    Clear-Work
    Stop-WithMessage 'the backup was not opened or not accepted (the line above says why). Nothing was changed.'
}

try {
    Write-Step 'stopping Agent Zaaheen while its data is replaced...'
    [void](Invoke-Program 'docker' @('compose', 'stop', 'app'))
    Write-Step "replacing the database with the backup's (pg_restore, inside the database container)..."
    if (-not (Invoke-Program 'docker' @('compose', 'exec', '-T', 'db', 'psql', '-U', 'postgres', '-d', 'postgres', '-v', 'ON_ERROR_STOP=1', '-q', '-c', 'DROP DATABASE IF EXISTS agentzaaheen WITH (FORCE);'))) {
        Stop-WithMessage 'the old database could not be removed. Your backup file is unchanged: run this again with it.'
    }
    if (-not (Invoke-Program 'docker' @('compose', 'exec', '-T', '--user', '10001:10001', 'db', 'pg_restore', '-U', 'postgres', '-d', 'postgres', '--create', '--exit-on-error', '/backup-work/restore/db.dump'))) {
        Stop-WithMessage 'the database could not be restored. Your backup file is unchanged: run this again with it.'
    }
    Write-Step 'putting back the app data and its vault master key...'
    if (-not (Invoke-Program 'docker' @('compose', 'run', '--rm', '--no-deps', '-T', 'app', 'python', '-m', 'tools.bundle_backup', 'put-data'))) {
        Stop-WithMessage 'the app data could not be put back. Your backup file is unchanged: run this again with it.'
    }
} finally {
    Clear-Work
}

[void](Invoke-Program 'docker' @('compose', 'up', '-d', 'app'))
if (-not (Wait-Healthy)) {
    Show-Unhealthy
    exit 1
}
if (Test-ProfileOn 'tunnel') {
    # cloudflared reads its token only when it starts: restarted now, it finds none (a restored copy is in
    # standby) and waits, so this box can never take visitors from the live one. Go live hands it the token.
    Write-Step 'restarting the Cloudflare Tunnel so it lets go: it waits, held, until Go live on the page.'
    if (-not (Invoke-Program 'docker' @('compose', 'restart', 'tunnel'))) {
        Write-Step 'NOTE: the tunnel could not be restarted; run: docker compose restart tunnel'
    }
} else {
    Write-Step 'if the old box ran the Cloudflare Tunnel, the backup brought its token: .\install.ps1 -Tunnel turns it on here (held until Go live).'
}
Write-Step "restored. Agent Zaaheen is running at $(Get-PageAddress); sign in with a passkey from the backup."
Write-Step "it starts in standby: it reads no mailbox and sends nothing. When this copy should take over, switch the old one off, then press Go live on the dashboard (the owner's passkey)."

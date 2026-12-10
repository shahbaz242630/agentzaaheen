# Restore Agent Zaaheen from a backup made by backup.ps1 or backup.sh. Everything in this install is replaced.
#
#   .\restore.ps1 D:\Backups\agentzaaheen-backup-....age
#
# On a new computer: run .\install.ps1 first (it starts an empty Agent Zaaheen), then this.
# age asks for the backup's passphrase.

param([string]$Archive)

$Who = 'restore'
. (Join-Path $PSScriptRoot 'common.ps1')

if (-not $Archive) { Stop-WithMessage 'say which backup file to restore, for example: .\restore.ps1 D:\Backups\agentzaaheen-backup-2026-01-01-120000.age' }
if (-not (Test-Path -LiteralPath $Archive -PathType Leaf)) { Stop-WithMessage "there is no file '$Archive'." }
if ([Console]::IsInputRedirected) { Stop-WithMessage 'run this in a terminal window: age asks you to type the backup passphrase.' }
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
if (-not (Invoke-Program 'docker' @('compose', 'exec', 'app', 'python', '-m', 'tools.bundle_backup', 'unpack'))) {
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
Write-Step "restored. Agent Zaaheen is running at $(Get-PageAddress); sign in with a passkey from the backup."
Write-Step "it starts in standby: it reads no mailbox and sends nothing. When this copy should take over, switch the old one off, then press Go live on the dashboard (the owner's passkey)."

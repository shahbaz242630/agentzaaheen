# Back up Agent Zaaheen: the database and the app data (with the vault master key), in one encrypted file.
#
#   .\backup.ps1 D:\Backups
#
# age asks you for a passphrase (twice). It is never saved anywhere: keep it in a password manager.
# Without it the backup cannot be opened by anyone, us included. An empty answer makes age invent a
# strong one and show it once.

param([string]$Folder)

$Who = 'backup'
. (Join-Path $PSScriptRoot 'common.ps1')

if (-not $Folder) { Stop-WithMessage 'say which folder to keep the backup in, for example: .\backup.ps1 D:\Backups' }
if (-not (Test-Path -LiteralPath $Folder -PathType Container)) {
    Stop-WithMessage "the folder '$Folder' does not exist. Make it first (best on a disk that is not this computer's)."
}
if ([Console]::IsInputRedirected) { Stop-WithMessage 'run this in a terminal window: age asks you to type the backup passphrase.' }
$Folder = (Resolve-Path -LiteralPath $Folder).Path

Assert-Docker
Assert-Installed
if (-not (Test-AppRunning)) { Stop-WithMessage 'Agent Zaaheen is not running. Start it with .\install.ps1, then run this again.' }

$stamp = (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd-HHmmss')
$target = Join-Path $Folder "agentzaaheen-backup-$stamp.age"
if (Test-Path -LiteralPath $target) { Stop-WithMessage "'$target' is already there; wait a second and run this again." }

function Clear-Work { [void](Test-Program 'docker' @('compose', 'exec', '-T', 'app', 'python', '-m', 'tools.bundle_backup', 'clean')) }

try {
    Clear-Work
    Write-Step 'copying the database (pg_dump, inside the database container)...'
    if (-not (Invoke-Program 'docker' @('compose', 'exec', '-T', '--user', '10001:10001', 'db', 'pg_dump', '-U', 'postgres', '-d', 'agentzaaheen', '-Fc', '-f', '/backup-work/db.dump'))) {
        Stop-WithMessage 'the database could not be copied. Nothing was saved.'
    }
    # The database's version (its latest applied migration) goes in the backup, so a restore can check it.
    $schema = Get-ProgramOutput 'docker' @('compose', 'exec', '-T', 'db', 'psql', '-U', 'postgres', '-d', 'agentzaaheen', '-tAq', '-c', 'SELECT max(version) FROM agentzaaheen.schema_migrations;')
    if (-not $schema) { Stop-WithMessage "the database's version could not be read. Nothing was saved." }
    if (-not (Invoke-Program 'docker' @('compose', 'exec', 'app', 'python', '-m', 'tools.bundle_backup', 'pack', '--schema', $schema))) {
        Stop-WithMessage 'the backup was not sealed. Nothing was saved.'
    }
    if (-not (Invoke-Program 'docker' @('compose', 'cp', 'app:/backup-work/backup.age', $target))) {
        Stop-WithMessage "the backup could not be copied to '$Folder'."
    }
    if (-not (Test-Path -LiteralPath $target) -or (Get-Item -LiteralPath $target).Length -eq 0) {
        Stop-WithMessage "the backup file in '$Folder' is empty; it was not saved."
    }
    Write-Step "saved $target ($((Get-Item -LiteralPath $target).Length) bytes)."
    Write-Step 'Keep the passphrase safe: without it this backup cannot be opened. Keep a copy off this computer.'
} finally {
    Clear-Work
}

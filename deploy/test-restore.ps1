# Prove a backup really restores (ADR-047 slice 4): restore it into a throwaway copy of Agent Zaaheen,
# in standby, check it, then remove the copy. The live install is never touched. (test-restore.sh's twin.)
#
#   .\test-restore.ps1 D:\Backups -Identity E:\private-key.txt                    the newest backup there
#   .\test-restore.ps1 D:\Backups\agentzaaheen-backup-....age -Identity E:\...    that backup
#
# Run it once a month (README, "Nightly backups"). It needs the private key (or, for a backup locked
# with a passphrase, a person to type it), which is never kept on this computer, so a person runs it.
# The key file is handed to restore.ps1, which passes it to age through a pipe; keep it on a USB stick.
#
# The throwaway copy is its own Compose project ("<project>-restore-test"), with its own database and
# app data, on its own port (AGENTZAAHEEN_TEST_PORT, 8799 by default), always in standby (it reads no
# mailbox and sends nothing). It needs about as much free memory as the live install (2.5 GB at most).
# It is removed at the end, whatever happened.

param([string]$Source, [string]$Identity)

$Who = 'test-restore'
. (Join-Path $PSScriptRoot 'common.ps1')

if (-not $Source) {
    Stop-WithMessage 'say which backup (or backup folder) to test, for example: .\test-restore.ps1 D:\Backups -Identity E:\agentzaaheen-backup-key.txt'
}
if (Test-Path -LiteralPath $Source -PathType Container) {
    $Source = (Resolve-Path -LiteralPath $Source).Path
    $LogFile = Join-Path $Source 'agentzaaheen-backup.log'
    $newest = @(Get-ChildItem -LiteralPath $Source -File -Filter 'agentzaaheen-backup-*.age' |
            Where-Object { $_.Name -match '^agentzaaheen-backup-[0-9-]+\.age$' } | Sort-Object Name) | Select-Object -Last 1
    if (-not $newest) { Stop-WithMessage "there is no backup (agentzaaheen-backup-*.age) in '$Source'." }
    $Archive = $newest.FullName
} else {
    $Archive = $Source
}
if (-not (Test-Path -LiteralPath $Archive -PathType Leaf)) { Stop-WithMessage "there is no file '$Archive'." }
$Archive = (Resolve-Path -LiteralPath $Archive).Path
if ($Identity) {
    if (-not (Test-Path -LiteralPath $Identity -PathType Leaf)) { Stop-WithMessage "there is no private key file '$Identity'." }
    $Identity = (Resolve-Path -LiteralPath $Identity).Path
} elseif ([Console]::IsInputRedirected) {
    Stop-WithMessage 'run this in a terminal window: age asks you to type the backup passphrase (or give the private key with -Identity).'
}

Assert-Docker
Assert-Installed
$live = Get-ProjectName
$copy = "$live-restore-test"
$port = if ($env:AGENTZAAHEEN_TEST_PORT) { $env:AGENTZAAHEEN_TEST_PORT } else { '8799' }
$livePort = Get-Setting 'AGENTZAAHEEN_PORT'
if (-not $livePort) { $livePort = '8765' }
if ($port -eq $livePort) {
    Stop-WithMessage "the test copy's port ($port) is the live install's. Set AGENTZAAHEEN_TEST_PORT to a free port and run this again."
}
$image = "$live-app:current"
if (-not (Test-Program 'docker' @('image', 'inspect', $image))) {
    Stop-WithMessage "there is no Agent Zaaheen image here yet ($image). Run .\install.ps1 first."
}

# The throwaway copy's own Compose project: every call here names it with "-p" (which beats every other
# way of naming one). restore.ps1 runs plain "docker compose", so it is pointed at the copy by these
# settings, which beat .env's, for this window only (they are put back at the end). Before restore.ps1
# runs, it is checked that plain "docker compose" really reaches the copy and not the live install.
$copyCompose = @('compose', '-p', $copy)
$liveCompose = @('compose', '-p', $live)
$settings = [ordered]@{
    AGENTZAAHEEN_TEST_COPY  = $copy
    COMPOSE_PROJECT_NAME    = $copy
    AGENTZAAHEEN_PORT       = $port
    AGENTZAAHEEN_BIND       = '127.0.0.1'
    AGENTZAAHEEN_STANDBY    = '1'
    AGENTZAAHEEN_SEND       = '0'
    AGENTZAAHEEN_YES        = '1'
}
$before = @{}
foreach ($name in $settings.Keys) {
    $before[$name] = [Environment]::GetEnvironmentVariable($name)
    [Environment]::SetEnvironmentVariable($name, $settings[$name])
}

$passed = $false
try {
    Write-Step "testing $Archive in a throwaway copy ('$copy', port $port, in standby). The live install is not touched."
    if (-not (Test-Program 'docker' @('image', 'tag', $image, "$copy-app:current"))) {
        Stop-WithMessage "could not prepare the throwaway copy's image."
    }
    # Only the database and the app, by name: no optional service (such as the local model) starts.
    if (-not (Invoke-Program 'docker' ($copyCompose + @('up', '-d', '--no-build', 'db', 'app')))) {
        Stop-WithMessage 'the throwaway copy did not start.'
    }
    $copyApp = Get-ProgramOutput 'docker' ($copyCompose + @('ps', '-q', 'app'))
    $plainApp = Get-ProgramOutput 'docker' @('compose', 'ps', '-q', 'app')
    $liveApp = Get-ProgramOutput 'docker' ($liveCompose + @('ps', '-q', 'app'))
    if (-not $copyApp -or $plainApp -ne $copyApp -or $copyApp -eq $liveApp) {
        Stop-WithMessage "plain 'docker compose' does not reach the throwaway copy here, so nothing was restored (to keep the live install safe). Next: check that COMPOSE_PROJECT_NAME is not forced elsewhere, then run this again."
    }
    if (-not (Wait-Healthy)) {
        Show-Unhealthy
        Stop-WithMessage 'the throwaway copy did not start, so the backup was not tested.'
    }

    # restore.ps1 runs in its own PowerShell (this same one: Windows PowerShell or PowerShell 7), in this
    # window, so its exit code says for certain whether it worked. It gets the settings above.
    $shell = (Get-Process -Id $PID).Path
    $restoreArgs = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', (Join-Path $PSScriptRoot 'restore.ps1'), $Archive)
    if ($Identity) { $restoreArgs += @('-Identity', $Identity) }
    if (-not (Invoke-Program $shell $restoreArgs)) { Stop-WithMessage 'the restore into the throwaway copy did not work.' }

    Write-Step 'checking the restored copy...'
    if (-not (Test-Program 'docker' ($copyCompose + @('exec', '-T', 'app', 'python', '-m', 'tools.bundle_start', '--health')))) {
        Stop-WithMessage "the restored copy's page does not answer."
    }
    if (-not (Test-Program 'docker' ($copyCompose + @('exec', '-T', 'app', 'test', '-f', '/data/standby')))) {
        Stop-WithMessage 'the restored copy is not in standby (it should always be after a restore).'
    }
    $version = @('exec', '-T', 'db', 'psql', '-U', 'postgres', '-d', 'agentzaaheen', '-tAq', '-c', 'SELECT max(version) FROM agentzaaheen.schema_migrations;')
    $restored = (Get-ProgramOutput 'docker' ($copyCompose + $version)) -replace '\s', ''
    if (-not $restored) { Stop-WithMessage "the restored database's version could not be read." }
    # The live install's database version (read only), to compare with: the same app must have brought
    # the restored database to the same version.
    $current = (Get-ProgramOutput 'docker' ($liveCompose + $version)) -replace '\s', ''
    if ($current -and $restored -ne $current) {
        Stop-WithMessage "the restored database is at version $restored, the live one at ${current}: it was not brought up to date."
    }

    $passed = $true
    $same = if ($current) { ' (the same as the live install)' } else { '' }
    Write-Step "test restore PASSED: $Archive opened, restored into a throwaway copy in standby, its page answered and its database is at version $restored$same. Next: nothing; test again next month."
} finally {
    Write-Step 'removing the throwaway copy (its database, app data and image tag)...'
    [void](Test-Program 'docker' ($copyCompose + @('down', '--volumes', '--remove-orphans')))
    [void](Test-Program 'docker' @('image', 'rm', "$copy-app:current"))
    foreach ($name in $settings.Keys) { [Environment]::SetEnvironmentVariable($name, $before[$name]) }
    if (-not $passed) {
        Write-Step "test restore FAILED: $Archive could not be proven to restore. Why: the lines above. Next: fix that and run this again; until then, do not count on this backup."
    }
}

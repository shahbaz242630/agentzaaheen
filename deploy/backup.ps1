# Back up Agent Zaaheen: the database and the app data (with the vault master key), in one encrypted file.
#
#   .\backup.ps1 D:\Backups            make one backup in that folder
#   .\backup.ps1 D:\Backups -Prune     the same, then keep only 7 daily, 4 weekly and 6 monthly backups in
#                                      the folder (what the nightly task runs)
#
# How it is locked (README, "Nightly backups"):
# - with a public key, when /data/config/backup-recipient.txt holds one (age1...): no passphrase is asked,
#   so a scheduled task can run this at night. Only the private key, kept OFF this computer, opens it.
# - otherwise age asks you for a passphrase (twice). It is never saved anywhere: keep it in a password
#   manager. An empty answer makes age invent a strong one and show it once.
# When /data/config/offsite.yaml is set up, the backup is also copied off this computer (any
# S3-compatible store, such as Cloudflare R2). When /data/config/backup-ping.txt holds a Healthchecks
# ping URL, the backup tells Healthchecks it began, and then that it worked or FAILED, so a failed (or
# missing) backup alerts someone. Every line is also kept in agentzaaheen-backup.log.

param([string]$Folder, [switch]$Prune)

$Who = 'backup'
. (Join-Path $PSScriptRoot 'common.ps1')

if (-not $Folder) { Stop-WithMessage 'say which folder to keep the backup in, for example: .\backup.ps1 D:\Backups' }
if (-not (Test-Path -LiteralPath $Folder -PathType Container)) {
    Stop-WithMessage "the folder '$Folder' does not exist. Make it first (best on a disk that is not this computer's)."
}
$Folder = (Resolve-Path -LiteralPath $Folder).Path
$LogFile = Join-Path $Folder 'agentzaaheen-backup.log'

# Run a backup step inside the app with lines given on its standard input; its output lines and whether it worked.
function Invoke-WithInput([string[]]$Lines, [string[]]$Arguments) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        if ($Lines.Count -gt 0) {
            $out = @($Lines | & docker @Arguments 2>&1 | ForEach-Object { "$_" })
        } else {
            $out = @(& docker @Arguments 2>&1 | ForEach-Object { "$_" })
        }
        return @{ Ok = ($LASTEXITCODE -eq 0); Lines = $out }
    } catch {
        return @{ Ok = $false; Lines = @() }
    } finally {
        $ErrorActionPreference = $saved
    }
}

# Tell Healthchecks (tools/bundle_ping.py, when config/backup-ping.txt is set up): start, success or fail.
# Its lines go to the log; a ping that fails never fails the backup.
function Send-AlertPing([string]$Kind) {
    $ping = Invoke-WithInput @() @('compose', 'exec', '-T', 'app', 'python', '-m', 'tools.bundle_ping', $Kind)
    foreach ($line in $ping.Lines) { if ($line) { Write-Step $line } }
}

function Clear-Work { [void](Test-Program 'docker' @('compose', 'exec', '-T', 'app', 'python', '-m', 'tools.bundle_backup', 'clean')) }

$saved = $false
$offsiteOk = $true
$appUp = $false
$finished = $false
try {
    Assert-Docker
    Assert-Installed
    if (-not (Test-AppRunning)) { Stop-WithMessage 'Agent Zaaheen is not running. Start it with .\install.ps1, then run this again.' }
    $appUp = $true
    Send-AlertPing 'start'

    $mode = Get-ProgramOutput 'docker' @('compose', 'exec', '-T', 'app', 'python', '-m', 'tools.bundle_backup', 'mode')
    if (-not $mode) { Stop-WithMessage 'the backup settings could not be used (run it again in a window to see why). Nothing was saved.' }
    if ($mode -ne 'key' -and [Console]::IsInputRedirected) {
        Stop-WithMessage "no one is here to type a passphrase (this ran without a window, for example from a scheduled task). For backups without a person, put your age public key in /data/config/backup-recipient.txt (README, 'Nightly backups'). Nothing was saved."
    }

    $stamp = (Get-Date).ToUniversalTime().ToString('yyyy-MM-dd-HHmmss')
    $name = "agentzaaheen-backup-$stamp.age"
    $target = Join-Path $Folder $name
    if (Test-Path -LiteralPath $target) { Stop-WithMessage "'$target' is already there; wait a second and run this again." }

    Clear-Work
    Write-Step 'copying the database (pg_dump, inside the database container)...'
    if (-not (Invoke-Program 'docker' @('compose', 'exec', '-T', '--user', '10001:10001', 'db', 'pg_dump', '-U', 'postgres', '-d', 'agentzaaheen', '-Fc', '-f', '/backup-work/db.dump'))) {
        Stop-WithMessage 'the database could not be copied. Nothing was saved.'
    }
    # The database's version (its latest applied migration) goes in the backup, so a restore can check it.
    $schema = Get-ProgramOutput 'docker' @('compose', 'exec', '-T', 'db', 'psql', '-U', 'postgres', '-d', 'agentzaaheen', '-tAq', '-c', 'SELECT max(version) FROM agentzaaheen.schema_migrations;')
    if (-not $schema) { Stop-WithMessage "the database's version could not be read. Nothing was saved." }
    # Sealed to the public key: no terminal needed. Otherwise age asks for the passphrase in this window.
    $exec = if ($mode -eq 'key') { @('compose', 'exec', '-T') } else { @('compose', 'exec') }
    if (-not (Invoke-Program 'docker' ($exec + @('app', 'python', '-m', 'tools.bundle_backup', 'pack', '--schema', $schema)))) {
        Stop-WithMessage 'the backup was not sealed. Nothing was saved.'
    }
    if (-not (Invoke-Program 'docker' @('compose', 'cp', 'app:/backup-work/backup.age', $target))) {
        Stop-WithMessage "the backup could not be copied to '$Folder'."
    }
    if (-not (Test-Path -LiteralPath $target) -or (Get-Item -LiteralPath $target).Length -eq 0) {
        Stop-WithMessage "the backup file in '$Folder' is empty; it was not saved."
    }
    $saved = $true
    $size = (Get-Item -LiteralPath $target).Length
    if ($mode -eq 'key') {
        Write-Step "backup ok: saved $target ($size bytes), locked to the public key in config/backup-recipient.txt. Only the private key (kept off this computer) opens it. Next: nothing to do."
    } else {
        Write-Step "backup ok: saved $target ($size bytes), locked with the passphrase just typed. Next: keep the passphrase safe; without it this backup cannot be opened."
    }

    # A copy off this computer, when one is set up (tools/bundle_offsite.py says what it did, or why not).
    $offsite = Invoke-WithInput @() @('compose', 'exec', '-T', 'app', 'python', '-m', 'tools.bundle_offsite', 'upload', $name)
    foreach ($line in $offsite.Lines) { if ($line) { Write-Step $line } }
    if (-not $offsite.Ok) {
        $offsiteOk = $false
        Write-Step "upload FAILED: the backup is saved in $Folder, but no copy left this computer. Why: the lines above. Next: fix that; the next backup tries again."
    }

    if ($Prune) {
        $names = @(Get-ChildItem -LiteralPath $Folder -File -Filter 'agentzaaheen-backup-*.age' | ForEach-Object { $_.Name })
        $plan = Invoke-WithInput $names @('compose', 'exec', '-T', 'app', 'python', '-m', 'tools.bundle_backup', 'prune-plan')
        if (-not $plan.Ok) {
            Write-Step 'prune skipped: the list of old backups could not be worked out, so nothing was removed. Next: nothing urgent; the next backup tries again.'
        } else {
            $gone = @()
            foreach ($old in $plan.Lines) {
                # Only a backup's own name is ever removed: never a path, never tonight's backup.
                if ($old -notmatch '^agentzaaheen-backup-[0-9-]+\.age$' -or $old -eq $name) { continue }
                Remove-Item -LiteralPath (Join-Path $Folder $old) -Force
                $gone += $old
            }
            if ($gone.Count -gt 0) {
                Write-Step "pruned: removed $($gone.Count) old backups from $Folder, because the rule keeps 7 daily, 4 weekly and 6 monthly: $($gone -join ' '). Next: nothing to do."
            } else {
                Write-Step "pruned: nothing to remove from $Folder (every backup there is within 7 daily, 4 weekly and 6 monthly)."
            }
        }
    }
    $finished = $true
} finally {
    Clear-Work
    if (-not $saved) {
        Write-Step "backup FAILED: no new backup was saved. Why: the line above. Next: fix that, then run .\backup.ps1 $Folder by hand to see it work."
    }
    if ($appUp) {
        if ($finished -and $offsiteOk) { Send-AlertPing 'success' } else { Send-AlertPing 'fail' }
    } elseif (-not $finished) {
        Write-Step "the failure could not be sent to an alert ping (Agent Zaaheen was not reached). If one is set up, Healthchecks alerts you by itself when no 'backup ok' arrives in time."
    }
}
if (-not $offsiteOk) { exit 1 }

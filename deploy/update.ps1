# Update Agent Zaaheen to the newest code, and go back to the version before if it does not start.
#
#   .\update.ps1             get the newest code (git pull), rebuild, start, check
#   .\update.ps1 -NoPull     rebuild from the code already in this folder (a release you unpacked)
#   .\update.ps1 -DryRun     only say what would be done
#
# Database updates (migrations) run when the new version starts. Make a backup first (.\backup.ps1):
# going back to the version before restores its program, not a database the new version changed.

param([switch]$NoPull, [switch]$DryRun)

$Who = 'update'
. (Join-Path $PSScriptRoot 'common.ps1')

function Invoke-Step([string]$Program, [string[]]$Arguments) {
    if ($DryRun) {
        Write-Step "(dry run) would run: $Program $($Arguments -join ' ')"
        return $true
    }
    return (Invoke-Program $Program $Arguments)
}

Assert-Docker
Assert-Installed
$image = "$(Get-ProjectName)-app"
$repo = Split-Path -Parent $BundleDir

if (-not $NoPull) {
    if ((Get-Command git -ErrorAction SilentlyContinue) -and (Test-Program 'git' @('-C', $repo, 'rev-parse', '--is-inside-work-tree'))) {
        Write-Step 'getting the newest code (git pull, fast-forward only)...'
        if (-not (Invoke-Step 'git' @('-C', $repo, 'pull', '--ff-only'))) {
            Stop-WithMessage 'git could not update the code (local changes?). Nothing else was changed.'
        }
    } else {
        Write-Step 'this folder is not a git copy, so no code was downloaded; building from the code that is here.'
    }
}

$previous = $false
if (Test-Program 'docker' @('image', 'inspect', "${image}:current")) {
    Write-Step "keeping the version that runs now as ${image}:previous, to go back to if needed."
    if (-not (Invoke-Step 'docker' @('image', 'tag', "${image}:current", "${image}:previous"))) {
        Stop-WithMessage 'could not keep the version that runs now. Nothing else was changed.'
    }
    $previous = $true
}

Write-Step 'building the new version (this can take several minutes)...'
if (-not (Invoke-Step 'docker' @('compose', 'build', 'app'))) {
    Stop-WithMessage 'the new version could not be built; the version that runs now is unchanged.'
}
Write-Step 'starting the new version...'
[void](Invoke-Step 'docker' @('compose', 'up', '-d'))

if ($DryRun) {
    Write-Step '(dry run) would then wait for it to be healthy; if not, would run:'
    Write-Step "(dry run)   docker image tag ${image}:previous ${image}:current"
    Write-Step '(dry run)   docker compose up -d --no-build --force-recreate app'
    exit 0
}

if (Wait-Healthy) {
    Write-Step "updated. Agent Zaaheen is running at $(Get-PageAddress)."
    exit 0
}

Write-Step 'the new version did not start (its health check failed).'
[void](Invoke-Program 'docker' @('compose', 'logs', '--tail', '30', 'app'))
if (-not $previous) {
    Stop-WithMessage 'there is no earlier version on this computer to go back to. Fix what the log lines say, then run this again.'
}
Write-Step 'going back to the version that ran before...'
[void](Invoke-Program 'docker' @('image', 'tag', "${image}:previous", "${image}:current"))
[void](Invoke-Program 'docker' @('compose', 'up', '-d', '--no-build', '--force-recreate', 'app'))
if (Wait-Healthy) {
    Stop-WithMessage "went back to the version before; it is running at $(Get-PageAddress). The update was not applied: send the log lines above to whoever supports you."
}
Show-Unhealthy
Stop-WithMessage 'the version before did not start either. If the new version changed the database, restore your last backup (.\restore.ps1).'

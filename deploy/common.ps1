# Shared by install.ps1, update.ps1, backup.ps1 and restore.ps1 (ADR-044). Not run on its own.
# Works in Windows PowerShell 5.1 and PowerShell 7. Every script runs from this folder, so
# "docker compose" finds compose.yaml and .env here.

Set-StrictMode -Version 3.0
$ErrorActionPreference = 'Stop'

$BundleDir = $PSScriptRoot
$EnvFile = Join-Path $BundleDir '.env'
$HealthWaitS = if ($env:AGENTZAAHEEN_HEALTH_WAIT_S) { [int]$env:AGENTZAAHEEN_HEALTH_WAIT_S } else { 300 }
Set-Location -LiteralPath $BundleDir

function Write-Step([string]$Text) { Write-Host "${Who}: $Text" }

function Stop-WithMessage([string]$Text) {
    Write-Host "${Who}: $Text" -ForegroundColor Yellow
    exit 1
}

# Run a program quietly; $true when it worked. (Windows PowerShell 5.1 turns a native program's
# error output into a stopping error when it is redirected, so errors are allowed here only.)
function Test-Program([string]$Program, [string[]]$Arguments) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Program @Arguments *> $null
        return ($LASTEXITCODE -eq 0)
    } catch {
        return $false
    } finally {
        $ErrorActionPreference = $saved
    }
}

# Run a program in view; $true when it worked.
function Invoke-Program([string]$Program, [string[]]$Arguments) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        & $Program @Arguments
        return ($LASTEXITCODE -eq 0)
    } finally {
        $ErrorActionPreference = $saved
    }
}

# One program's output as text ("" when it fails).
function Get-ProgramOutput([string]$Program, [string[]]$Arguments) {
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $out = & $Program @Arguments 2> $null
        if ($LASTEXITCODE -ne 0) { return '' }
        return (($out | Out-String).Trim())
    } catch {
        return ''
    } finally {
        $ErrorActionPreference = $saved
    }
}

function Assert-Docker {
    if (-not (Get-Command docker -ErrorAction SilentlyContinue)) {
        Stop-WithMessage 'Docker is not installed. Install Docker Desktop from https://docs.docker.com/desktop/setup/install/windows-install/ and run this again.'
    }
    if (-not (Test-Program 'docker' @('info'))) {
        Stop-WithMessage 'Docker Desktop is installed but not running. Start Docker Desktop, wait until it says it is running, and run this again.'
    }
    if (-not (Test-Program 'docker' @('compose', 'version'))) {
        Stop-WithMessage "Docker Compose v2 ('docker compose') is missing. Update Docker Desktop and run this again."
    }
}

function Assert-Installed {
    if (-not (Test-Path -LiteralPath $EnvFile)) {
        Stop-WithMessage 'there is no .env next to compose.yaml, so Agent Zaaheen is not installed here. Run .\install.ps1 first.'
    }
    $secret = Join-Path $BundleDir 'secrets\db_password'
    if (-not (Test-Path -LiteralPath $secret) -or (Get-Item -LiteralPath $secret).Length -eq 0) {
        Stop-WithMessage 'there is no database secret (secrets\db_password). Run .\install.ps1: it makes one, or moves it out of an older .env.'
    }
}

# One value from .env ("" when it is not there).
function Get-Setting([string]$Name) {
    if (-not (Test-Path -LiteralPath $EnvFile)) { return '' }
    $value = ''
    foreach ($line in Get-Content -LiteralPath $EnvFile) {
        if ($line.StartsWith("$Name=")) { $value = $line.Substring($Name.Length + 1) }
    }
    return $value
}

function Get-ProjectName {
    $name = Get-Setting 'COMPOSE_PROJECT_NAME'
    if ($name) { return $name } else { return 'agentzaaheen' }
}

function Get-PageAddress {
    $port = Get-Setting 'AGENTZAAHEEN_PORT'
    if (-not $port) { $port = '8765' }
    return "http://localhost:$port"
}

function Test-AppRunning {
    return [bool](Get-ProgramOutput 'docker' @('compose', 'ps', '-q', '--status', 'running', 'app'))
}

# Wait until the app says it is healthy; $true when it is. $false after $HealthWaitS seconds, or as
# soon as it has crashed and restarted twice (a version that cannot start never becomes healthy).
function Wait-Healthy {
    $id = Get-ProgramOutput 'docker' @('compose', 'ps', '-q', 'app')
    if (-not $id) { return $false }
    $first = [int](Get-ProgramOutput 'docker' @('inspect', '--format', '{{.RestartCount}}', $id))
    Write-Step "waiting for Agent Zaaheen to start (database set-up and updates run first; up to $([int]($HealthWaitS / 60)) minutes)..."
    $waited = 0
    while ($waited -lt $HealthWaitS) {
        $status = Get-ProgramOutput 'docker' @('inspect', '--format', '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}', $id)
        if ($status -eq 'healthy') { return $true }
        if ($status -eq 'unhealthy' -or -not $status) { return $false }
        $restarts = [int](Get-ProgramOutput 'docker' @('inspect', '--format', '{{.RestartCount}}', $id))
        if (($restarts - $first) -ge 2) {
            Write-Step "it stopped and restarted $($restarts - $first) times while starting."
            return $false
        }
        Start-Sleep -Seconds 3
        $waited += 3
    }
    return $false
}

function Show-Unhealthy {
    Write-Step 'Agent Zaaheen did not start. Its last log lines say why:'
    [void](Invoke-Program 'docker' @('compose', 'logs', '--tail', '30', 'app'))
    Write-Step 'Fix what they say (or ask for help with them), then run this again.'
}

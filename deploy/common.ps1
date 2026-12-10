# Shared by install.ps1, update.ps1, backup.ps1, restore.ps1 and test-restore.ps1 (ADR-044, ADR-047).
# Not run on its own.
# Works in Windows PowerShell 5.1 and PowerShell 7. Every script runs from this folder, so
# "docker compose" finds compose.yaml and .env here.

Set-StrictMode -Version 3.0
$ErrorActionPreference = 'Stop'

$BundleDir = $PSScriptRoot
$EnvFile = Join-Path $BundleDir '.env'
$HealthWaitS = if ($env:AGENTZAAHEEN_HEALTH_WAIT_S) { [int]$env:AGENTZAAHEEN_HEALTH_WAIT_S } else { 300 }
Set-Location -LiteralPath $BundleDir

# $LogFile (set by backup.ps1 and test-restore.ps1): every line is also kept there, with the time, so a backup that ran at
# night without a person can be read about in the morning.
$LogFile = ''

function Write-LogLine([string]$Text) {
    if (-not $LogFile) { return }
    try {
        $time = (Get-Date).ToUniversalTime().ToString('yyyy-MM-ddTHH:mm:ssZ')
        Add-Content -LiteralPath $LogFile -Value "$time ${Who}: $Text" -Encoding UTF8
    } catch {
        Write-Host "${Who}: (could not write to the log file $LogFile)"
    }
}

function Write-Step([string]$Text) {
    Write-Host "${Who}: $Text"
    Write-LogLine $Text
}

function Stop-WithMessage([string]$Text) {
    Write-Host "${Who}: $Text" -ForegroundColor Yellow
    Write-LogLine $Text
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

# Whether the Compose profile $Name is on in .env's COMPOSE_PROFILES.
function Test-ProfileOn([string]$Name) {
    return (@((Get-Setting 'COMPOSE_PROFILES') -split ',' | ForEach-Object { $_.Trim() }) -contains $Name)
}

# Turn one Compose profile on or off in .env's COMPOSE_PROFILES, keeping the others as they are.
# Docker Compose reads COMPOSE_PROFILES from .env, so every later "docker compose up" follows it.
function Set-ComposeProfile([string]$Name, [bool]$On) {
    $kept = @((Get-Setting 'COMPOSE_PROFILES') -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ -and $_ -ne $Name })
    if ($On) { $kept += $Name }
    $lines = @(Get-Content -LiteralPath $EnvFile | Where-Object { -not $_.StartsWith('COMPOSE_PROFILES=') })
    $lines += "COMPOSE_PROFILES=$($kept -join ',')"
    $utf8 = New-Object System.Text.UTF8Encoding $false
    # Written in place, so the file keeps the owner-only access install.ps1 gave it.
    [System.IO.File]::WriteAllText($EnvFile, (($lines + '') -join "`n"), $utf8)
}

function Get-ProjectName {
    $name = Get-Setting 'COMPOSE_PROJECT_NAME'
    if ($name) { return $name } else { return 'agentzaaheen' }
}

function Get-PageAddress {
    $port = Get-Setting 'AGENTZAAHEEN_PORT'
    # A throwaway copy (test-restore.ps1, AGENTZAAHEEN_TEST_COPY) has its own port.
    if ($env:AGENTZAAHEEN_TEST_COPY -and $env:AGENTZAAHEEN_PORT) { $port = $env:AGENTZAAHEEN_PORT }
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

# ---- Ready-made images (ADR-044 slice 2) ----
# AGENTZAAHEEN_IMAGE in .env names a ready-made image (ghcr.io/OWNER/NAME:1.2.3 or ...@sha256:...);
# empty means "build it from this folder's code". The app always runs the local tag <project>-app:current.

$SignerIssuer = 'https://token.actions.githubusercontent.com'
$CosignHelp = 'https://docs.sigstore.dev/cosign/system_config/installation/'

# The repository part of an image name: no tag, no digest (ghcr.io/owner/name:1.2.3 -> ghcr.io/owner/name).
function Get-ImageRepo([string]$Ref) {
    $repo = ($Ref -split '@', 2)[0]
    $slash = $repo.LastIndexOf('/')
    $colon = $repo.LastIndexOf(':')
    if ($colon -gt $slash) { $repo = $repo.Substring(0, $colon) }
    return $repo
}

# Who must have signed an image, as a pattern for cosign: AGENTZAAHEEN_IMAGE_SIGNER from .env, else the
# release workflow (.github/workflows/images.yml, on a v-tag) of the GitHub repository the image is
# named after (ghcr.io/OWNER/NAME). "" when neither applies.
function Get-ImageSigner([string]$Repo) {
    $signer = Get-Setting 'AGENTZAAHEEN_IMAGE_SIGNER'
    if ($signer) { return $signer }
    if ($Repo -notmatch '^ghcr\.io/([^/]+)/([^/]+)$') { return '' }
    $path = ($Matches[1] + '/' + $Matches[2]).Replace('.', '\.')
    # (?i): the image name is lower case, the repository's own name may not be.
    return "(?i)^https://github\.com/$path/\.github/workflows/images\.yml@refs/tags/v[0-9]"
}

# Download the image named $Ref, check who signed it (when cosign is installed), and tag that exact
# digest as $Tag (this install's "current" version). Says what it did and why. Stops before tagging,
# so what runs now is unchanged, when the download or a signature check fails.
function Use-ReleaseImage([string]$Ref, [string]$Tag) {
    $repo = Get-ImageRepo $Ref
    Write-Step "downloading the ready-made image $Ref (named by AGENTZAAHEEN_IMAGE in .env)..."
    if (-not (Test-Program 'docker' @('pull', '--quiet', $Ref))) {
        Stop-WithMessage "could not download $Ref. Check the name in .env (AGENTZAAHEEN_IMAGE) and the internet connection. Nothing that runs was changed."
    }
    if ($Ref.Contains('@sha256:')) {
        $pinned = $repo + '@' + ($Ref -split '@', 2)[1]
    } else {
        $digests = Get-ProgramOutput 'docker' @('image', 'inspect', '--format', '{{range .RepoDigests}}{{println .}}{{end}}', $Ref)
        $pinned = @($digests -split "`r?`n" | Where-Object { $_.StartsWith("$repo@sha256:") }) | Select-Object -First 1
    }
    if (-not $pinned) {
        Stop-WithMessage "downloaded $Ref but Docker did not give its digest, so it cannot be pinned. Nothing that runs was changed."
    }
    $require = (Get-Setting 'AGENTZAAHEEN_REQUIRE_SIGNATURE') -eq '1'
    $signer = Get-ImageSigner $repo
    if (-not (Get-Command cosign -ErrorAction SilentlyContinue)) {
        if ($require) {
            Stop-WithMessage "AGENTZAAHEEN_REQUIRE_SIGNATURE=1 in .env, but cosign is not installed, so the signature cannot be checked. Install cosign ($CosignHelp) and run this again. Nothing that runs was changed."
        }
        Write-Step "NOTE: cosign is not installed, so this image's signature was NOT checked. To have it checked every time, install cosign: $CosignHelp"
    } elseif (-not $signer) {
        if ($require) {
            Stop-WithMessage "AGENTZAAHEEN_REQUIRE_SIGNATURE=1 in .env, but nobody is named to have signed $repo. Set AGENTZAAHEEN_IMAGE_SIGNER in .env (see README.md). Nothing that runs was changed."
        }
        Write-Step "NOTE: $repo is not a ghcr.io/OWNER/NAME image, so it is not known who should have signed it, and its signature was NOT checked. Set AGENTZAAHEEN_IMAGE_SIGNER in .env to have it checked."
    } else {
        Write-Step "checking the image's signature with cosign (it must come from $signer)..."
        if (Test-Program 'cosign' @('verify', '--certificate-oidc-issuer', $SignerIssuer, '--certificate-identity-regexp', $signer, $pinned)) {
            Write-Step 'the signature is good: this image was built and signed by that release workflow, and nobody has changed it since.'
        } else {
            Stop-WithMessage "the image's signature did NOT check out, so it was not used: it may not come from that release workflow, or it was changed. What runs now is unchanged. ($pinned) To see cosign's own words, run: cosign verify --certificate-oidc-issuer $SignerIssuer --certificate-identity-regexp '$signer' $pinned"
        }
    }
    if (-not (Test-Program 'docker' @('image', 'tag', $pinned, $Tag))) {
        Stop-WithMessage "could not tag $pinned as $Tag. Nothing that runs was changed."
    }
    Write-Step "this install now uses $pinned (pinned by its digest, so it cannot change underneath)."
}

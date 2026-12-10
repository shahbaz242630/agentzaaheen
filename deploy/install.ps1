# Install (or start again) Agent Zaaheen on this Windows computer with Docker Desktop (ADR-044).
# Safe to run again: an existing .env, the database secret (secrets\db_password) and every saved
# setting are kept.
#
#   .\install.ps1
#
# Optional, only for the first run: $env:AGENTZAAHEEN_PORT = '9000'; .\install.ps1 uses another port.
# If Windows refuses to run scripts: powershell -ExecutionPolicy Bypass -File .\install.ps1
#
# Cloudflare Tunnel (optional; README.md, "Cloudflare Tunnel"), at any run:
#   .\install.ps1 -TunnelTokenStdin   save the tunnel's token (pasted, or piped in) and turn the tunnel on
#   .\install.ps1 -Tunnel             turn the tunnel on with the token already saved (one a restore brought)
#   .\install.ps1 -NoTunnel           turn the tunnel off (the saved token is kept)
# The token is read from standard input only, never from the command line, and never shown or logged.

param([switch]$TunnelTokenStdin, [switch]$Tunnel, [switch]$NoTunnel)

$Who = 'install'
. (Join-Path $PSScriptRoot 'common.ps1')

if ($NoTunnel -and ($Tunnel -or $TunnelTokenStdin)) {
    Stop-WithMessage 'choose -NoTunnel or -Tunnel / -TunnelTokenStdin, not both. Nothing was changed.'
}
$token = ''
if ($TunnelTokenStdin) {
    # Read first, before anything else could use standard input. Not shown when typed or pasted.
    if ([Console]::IsInputRedirected) {
        $token = [Console]::In.ReadLine()
    } else {
        $secure = Read-Host -AsSecureString "${Who}: paste the tunnel token (it starts with eyJ; it is not shown), then press Enter"
        $token = (New-Object System.Net.NetworkCredential('', $secure)).Password
        Remove-Variable secure
    }
    if (-not $token -or -not $token.Trim()) { Stop-WithMessage 'no tunnel token was given on standard input. Nothing was changed.' }
}

Assert-Docker
Write-Step 'Docker and Docker Compose are ready.'

$secretDir = Join-Path $BundleDir 'secrets'
$secretFile = Join-Path $secretDir 'db_password'
$utf8 = New-Object System.Text.UTF8Encoding $false
$user = "$($env:USERDOMAIN)\$($env:USERNAME)"

# Only this Windows user may read or change the file (Docker Desktop reads it as this user).
function Set-OwnerOnly([string]$Path, [string]$What) {
    if (-not (Test-Program 'icacls' @($Path, '/inheritance:r', '/grant:r', "${user}:(R,W,D)"))) {
        Write-Step "note: could not limit $What to your Windows user; it is still only in this folder."
    }
}

# The database password lives in secrets\db_password, a Docker Compose secret (a file, never an
# environment variable). Never replaced once made.
if (-not (Test-Path -LiteralPath $secretDir)) { [void](New-Item -ItemType Directory -Path $secretDir) }
$legacy = Get-Setting 'AGENTZAAHEEN_DB_PASSWORD'
if ((Test-Path -LiteralPath $secretFile) -and (Get-Item -LiteralPath $secretFile).Length -gt 0) {
    Write-Step 'found the database secret from an earlier install (secrets\db_password); keeping it.'
} else {
    if ($legacy) {
        $value = $legacy
        Write-Step 'moving the database password from .env (an older install) into secrets\db_password.'
    } else {
        # 32 random bytes from Windows' secure generator, written as hex: no character needs quoting.
        $bytes = New-Object byte[] 32
        $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
        $generator.GetBytes($bytes)
        $generator.Dispose()
        $value = -join ($bytes | ForEach-Object { $_.ToString('x2') })
        Write-Step 'made a new random database secret in secrets\db_password (only you can read it).'
    }
    $new = "$secretFile.new"
    [System.IO.File]::WriteAllText($new, $value, $utf8)
    Remove-Variable value
    Set-OwnerOnly $new 'the database secret'
    Move-Item -LiteralPath $new -Destination $secretFile
}
if ($legacy) {
    # Older installs kept it in .env; from now on only the secret file has it.
    $kept = Get-Content -LiteralPath $EnvFile | Where-Object {
        -not ($_.StartsWith('AGENTZAAHEEN_DB_PASSWORD=') -or $_.StartsWith('# The database password'))
    }
    [System.IO.File]::WriteAllText($EnvFile, ((@($kept) + '') -join "`n"), $utf8)
    Write-Step 'removed the database password from .env; it is only in secrets\db_password now.'
}
Remove-Variable legacy

if (Test-Path -LiteralPath $EnvFile) {
    Write-Step 'found the settings file .env from an earlier install; keeping it.'
} else {
    $port = if ($env:AGENTZAAHEEN_PORT) { $env:AGENTZAAHEEN_PORT } else { '8765' }
    $number = 0
    if (-not [int]::TryParse($port, [ref]$number) -or $number -lt 1024 -or $number -gt 65535) {
        Stop-WithMessage "AGENTZAAHEEN_PORT must be a number between 1024 and 65535, not '$port'."
    }
    $project = if ($env:COMPOSE_PROJECT_NAME) { $env:COMPOSE_PROJECT_NAME } else { 'agentzaaheen' }
    $image = if ($env:AGENTZAAHEEN_IMAGE) { $env:AGENTZAAHEEN_IMAGE } else { '' }
    if ($image -notmatch '^[A-Za-z0-9._:/@-]*$') {
        Stop-WithMessage "AGENTZAAHEEN_IMAGE must be an image name such as ghcr.io/owner/agentzaaheen:1.2.3, not '$image'."
    }
    $text = @(
        "# Agent Zaaheen's settings, written by install.ps1. Keep this file private; it is never committed."
        '# (The database password is not here: it is in secrets\db_password.)'
        "COMPOSE_PROJECT_NAME=$project"
        '# The page: http://localhost:PORT, on this computer only (127.0.0.1).'
        "AGENTZAAHEEN_PORT=$number"
        'AGENTZAAHEEN_BIND=127.0.0.1'
        '# 1 = print a one-time code for setting up a passkey (lost passkeys, or a page not on 127.0.0.1).'
        'AGENTZAAHEEN_RECOVER_OWNER=0'
        '# 1 = alerts and the morning briefing may go to the phone (off until you turn it on; see README.md).'
        'AGENTZAAHEEN_SEND=0'
        '# Which Agent Zaaheen to run: empty = build it from the code in this folder; or a ready-made, signed'
        '# image such as ghcr.io/OWNER/agentzaaheen:1.2.3 (see README.md, "Ready-made images").'
        "AGENTZAAHEEN_IMAGE=$image"
        '# 1 = refuse a ready-made image whose signature cannot be checked (needs cosign installed).'
        'AGENTZAAHEEN_REQUIRE_SIGNATURE=0'
        ''
    ) -join "`n"
    $new = "$EnvFile.new"
    # UTF-8 without a byte-order mark, so Docker Compose reads the first line correctly.
    [System.IO.File]::WriteAllText($new, $text, $utf8)
    Set-OwnerOnly $new '.env'
    Move-Item -LiteralPath $new -Destination $EnvFile
    Write-Step 'wrote the settings file .env (only you can read it).'
}

if ($Tunnel -or $TunnelTokenStdin) {
    Set-ComposeProfile 'tunnel' $true
    Write-Step 'the Cloudflare Tunnel is on (COMPOSE_PROFILES in .env); only a live copy hands it its token.'
} elseif ($NoTunnel) {
    Set-ComposeProfile 'tunnel' $false
    Write-Step 'the Cloudflare Tunnel is off (COMPOSE_PROFILES in .env); its saved token is kept.'
    [void](Test-Program 'docker' @('compose', '--profile', 'tunnel', 'rm', '--stop', '--force', 'tunnel'))
}

$image = Get-Setting 'AGENTZAAHEEN_IMAGE'
$current ="$(Get-ProjectName)-app:current"
if (-not $image) {
    Write-Step 'AGENTZAAHEEN_IMAGE in .env is empty, so Agent Zaaheen is built from the code in this folder.'
    Write-Step 'starting Agent Zaaheen (the first time, Docker builds it first: this can take 5 to 15 minutes)...'
} elseif (Test-Program 'docker' @('image', 'inspect', $current)) {
    Write-Step "using the version already on this computer ($current); .\update.ps1 gets a newer one."
} else {
    Use-ReleaseImage $image $current
    Write-Step 'starting Agent Zaaheen...'
}
if (-not (Invoke-Program 'docker' @('compose', 'up', '-d'))) {
    Stop-WithMessage 'Docker could not start Agent Zaaheen; the lines above say why.'
}
if (-not (Wait-Healthy)) {
    Show-Unhealthy
    exit 1
}

if ($token) {
    # Through a pipe into the app, so the token is never on a command line.
    $saved = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $token.Trim() | & docker compose exec -T app python -m tools.bundle_tunnel set
        $ok = ($LASTEXITCODE -eq 0)
    } finally {
        $ErrorActionPreference = $saved
    }
    $token = ''
    if (-not $ok) { Stop-WithMessage 'the tunnel token was not saved (the line above says why). Agent Zaaheen itself is running.' }
}
if (Test-ProfileOn 'tunnel') {
    $port = Get-Setting 'AGENTZAAHEEN_PORT'
    if (-not $port) { $port = '8765' }
    Write-Step "Cloudflare Tunnel: in Cloudflare (Zero Trust, Networks, Tunnels, this tunnel, Public hostnames), each address must point to the service http://app:$port. Then save that https address as the site address on the page."
}

$address = Get-PageAddress
Write-Step "Agent Zaaheen is running. Open $address in a browser on this computer."
Write-Step 'The first time, the page asks you to set up your passkey (Windows Hello or a security key).'
Write-Step 'Make a backup now and then: .\backup.ps1 D:\Backups (see README.md).'

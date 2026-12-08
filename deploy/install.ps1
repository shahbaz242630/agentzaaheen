# Install (or start again) Agent Zaaheen on this Windows computer with Docker Desktop (ADR-044).
# Safe to run again: an existing .env, its passwords and every saved setting are kept.
#
#   .\install.ps1
#
# Optional, only for the first run: $env:AGENTZAAHEEN_PORT = '9000'; .\install.ps1 uses another port.
# If Windows refuses to run scripts: powershell -ExecutionPolicy Bypass -File .\install.ps1

$Who = 'install'
. (Join-Path $PSScriptRoot 'common.ps1')

Assert-Docker
Write-Step 'Docker and Docker Compose are ready.'

if (Test-Path -LiteralPath $EnvFile) {
    Write-Step 'found the settings file .env from an earlier install; keeping it and its passwords.'
} else {
    $port = if ($env:AGENTZAAHEEN_PORT) { $env:AGENTZAAHEEN_PORT } else { '8765' }
    $number = 0
    if (-not [int]::TryParse($port, [ref]$number) -or $number -lt 1024 -or $number -gt 65535) {
        Stop-WithMessage "AGENTZAAHEEN_PORT must be a number between 1024 and 65535, not '$port'."
    }
    $project = if ($env:COMPOSE_PROJECT_NAME) { $env:COMPOSE_PROJECT_NAME } else { 'agentzaaheen' }
    # 32 random bytes from Windows' secure generator, written as hex: no character needs quoting.
    $bytes = New-Object byte[] 32
    $generator = [System.Security.Cryptography.RandomNumberGenerator]::Create()
    $generator.GetBytes($bytes)
    $generator.Dispose()
    $password = -join ($bytes | ForEach-Object { $_.ToString('x2') })
    $text = @(
        "# Agent Zaaheen's settings, written by install.ps1. Keep this file private; it is never committed."
        "COMPOSE_PROJECT_NAME=$project"
        '# The database password, made at random for this install. Changing it here breaks the database.'
        "AGENTZAAHEEN_DB_PASSWORD=$password"
        '# The page: http://localhost:PORT, on this computer only (127.0.0.1).'
        "AGENTZAAHEEN_PORT=$number"
        'AGENTZAAHEEN_BIND=127.0.0.1'
        '# 1 = print a one-time code for setting up a passkey (lost passkeys, or a page not on 127.0.0.1).'
        'AGENTZAAHEEN_RECOVER_OWNER=0'
        ''
    ) -join "`n"
    $new = "$EnvFile.new"
    # UTF-8 without a byte-order mark, so Docker Compose reads the first line correctly.
    [System.IO.File]::WriteAllText($new, $text, (New-Object System.Text.UTF8Encoding $false))
    # Only this Windows user may read it.
    if (-not (Test-Program 'icacls' @($new, '/inheritance:r', '/grant:r', "$($env:USERDOMAIN)\$($env:USERNAME):(R,W,D)"))) {
        Write-Step 'note: could not limit .env to your Windows user; it is still only in this folder.'
    }
    Move-Item -LiteralPath $new -Destination $EnvFile
    Write-Step 'wrote the settings file .env with a new random database password (only you can read it).'
}

Write-Step 'starting Agent Zaaheen (the first time, Docker builds it first: this can take 5 to 15 minutes)...'
if (-not (Invoke-Program 'docker' @('compose', 'up', '-d'))) {
    Stop-WithMessage 'Docker could not start Agent Zaaheen; the lines above say why.'
}
if (-not (Wait-Healthy)) {
    Show-Unhealthy
    exit 1
}

$address = Get-PageAddress
Write-Step "Agent Zaaheen is running. Open $address in a browser on this computer."
Write-Step 'The first time, the page asks you to set up your passkey (Windows Hello or a security key).'
Write-Step 'Make a backup now and then: .\backup.ps1 D:\Backups (see README.md).'

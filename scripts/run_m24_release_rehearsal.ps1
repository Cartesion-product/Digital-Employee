[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$apiRoot = Join-Path $repoRoot 'saas\api'
$toolchain = Join-Path $env:LOCALAPPDATA 'Digital-Employee-dev\toolchain'

foreach ($bin in @(
    (Join-Path $toolchain 'node-v26.12.1-win-x64'),
    (Join-Path $toolchain 'pnpm-12.15.0')
)) {
    if (Test-Path -LiteralPath $bin) {
        $env:Path = "$bin;$env:Path"
    }
}

foreach ($name in @('docker.exe', 'uv.exe')) {
    if (-not (Get-Command $name -ErrorAction SilentlyContinue)) {
        throw "M24 release rehearsal requires $name on PATH."
    }
}

$manifest = Join-Path $repoRoot 'saas\deploy\release-manifest.json'
if (-not (Test-Path -LiteralPath $manifest)) {
    throw 'The release manifest is missing.'
}

try {
    Invoke-WebRequest -Uri 'http://127.0.0.1:5174' -TimeoutSec 4 | Out-Null
} catch {
    throw 'Start start-desktop.cmd first. M24 checks the managed Desktop renderer as part of the release gate.'
}

$env:M24_REQUIRE_DOCKER = '1'
Push-Location $repoRoot
try {
    Write-Host 'Stage 1/3: isolated clean migration, backup/restore, previous-release upgrade, and restart health'
    Push-Location $apiRoot
    try {
        & docker.exe compose -f compose.yaml --profile test up -d --wait postgres-test
        if ($LASTEXITCODE -ne 0) { throw "Test PostgreSQL startup failed with exit code $LASTEXITCODE" }
        & uv.exe run --locked --env-file .env python -m pytest -q -s tests/test_m24_release_rehearsal.py
        if ($LASTEXITCODE -ne 0) { throw "M24 database rehearsal failed with exit code $LASTEXITCODE" }
    } finally {
        Pop-Location
    }

    Write-Host 'Stage 2/3: server and management entrypoint health'
    foreach ($path in @('/', '/ops', '/account')) {
        $response = Invoke-WebRequest -Uri ("http://127.0.0.1:8012" + $path) -TimeoutSec 5
        if ($response.StatusCode -ne 200) {
            throw "SaaS web entrypoint $path returned HTTP $($response.StatusCode)."
        }
    }
    $ready = Invoke-RestMethod -Uri 'http://127.0.0.1:8012/health/ready' -TimeoutSec 5
    if ($ready.status -ne 'ready') { throw 'The managed API is not ready.' }

    Write-Host 'Stage 3/3: Desktop account, workspace, billing, and release UI regression'
    & pnpm.exe --dir apps/desktop exec vitest run `
        electron/portal-session.test.ts `
        electron/saas-account-workspace-access.test.ts `
        electron/saas-release.test.ts `
        src/app/settings/saas-account-settings.test.tsx `
        src/app/settings/saas-billing.test.tsx `
        src/app/settings/saas-catalog.test.tsx
    if ($LASTEXITCODE -ne 0) { throw "Desktop release regression failed with exit code $LASTEXITCODE" }
} finally {
    Pop-Location
}

Write-Host 'M24 release rehearsal passed. No credentials or test reports were persisted.'

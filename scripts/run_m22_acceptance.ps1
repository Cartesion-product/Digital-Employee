[CmdletBinding()]
param()

$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$apiRoot = Join-Path $repoRoot 'saas\api'
$toolchain = Join-Path $env:LOCALAPPDATA 'Digital-Employee-dev\toolchain'

$nodeBin = Join-Path $toolchain 'node-v26.12.1-win-x64'
$pnpmBin = Join-Path $toolchain 'pnpm-12.15.0'
foreach ($bin in @($nodeBin, $pnpmBin)) {
    if (Test-Path -LiteralPath $bin) {
        $env:Path = "$bin;$env:Path"
    }
}

if (-not $env:SAAS_AGENT_PYTHON) {
    $candidate = 'D:\Anaconda_envs\envs\Digital-Employee\python.exe'
    if (Test-Path -LiteralPath $candidate) {
        $env:SAAS_AGENT_PYTHON = $candidate
    }
}

if (-not $env:SAAS_TEST_ELECTRON) {
    $candidate = Join-Path $env:LOCALAPPDATA 'Digital-Employee-dev\toolchain\electron-verified\electron.exe'
    if (Test-Path -LiteralPath $candidate) {
        $env:SAAS_TEST_ELECTRON = $candidate
    }
}

if (-not $env:HERMES_GIT_BASH_PATH) {
    $gitCommand = Get-Command git.exe -ErrorAction SilentlyContinue
    if ($gitCommand) {
        $gitRoot = Split-Path (Split-Path $gitCommand.Source)
        $candidate = Join-Path $gitRoot 'bin\bash.exe'
        if (Test-Path -LiteralPath $candidate) {
            $env:HERMES_GIT_BASH_PATH = $candidate
        }
    }
}

foreach ($entry in @(
    @{ Name = 'node.exe'; Path = (Get-Command node.exe -ErrorAction SilentlyContinue).Source },
    @{ Name = 'pnpm.exe'; Path = (Get-Command pnpm.exe -ErrorAction SilentlyContinue).Source },
    @{ Name = 'uv.exe'; Path = (Get-Command uv.exe -ErrorAction SilentlyContinue).Source },
    @{ Name = 'docker.exe'; Path = (Get-Command docker.exe -ErrorAction SilentlyContinue).Source }
)) {
    if (-not $entry.Path) {
        throw "M22 acceptance requires $($entry.Name) on PATH."
    }
}

if (-not $env:SAAS_AGENT_PYTHON -or -not (Test-Path -LiteralPath $env:SAAS_AGENT_PYTHON)) {
    throw 'Set SAAS_AGENT_PYTHON to the Hermes Python 3.14 interpreter used by Desktop.'
}

if (-not $env:SAAS_TEST_ELECTRON -or -not (Test-Path -LiteralPath $env:SAAS_TEST_ELECTRON)) {
    throw 'Set SAAS_TEST_ELECTRON to the verified Electron executable.'
}

if (-not $env:HERMES_GIT_BASH_PATH -or -not (Test-Path -LiteralPath $env:HERMES_GIT_BASH_PATH)) {
    throw 'Set HERMES_GIT_BASH_PATH to Git for Windows bin\bash.exe for real Electron Agent tools.'
}

try {
    Invoke-WebRequest -Uri 'http://127.0.0.1:5174' -TimeoutSec 4 | Out-Null
} catch {
    throw 'Start start-desktop.cmd first. M22 cross-process acceptance uses its local Desktop renderer on port 5174.'
}

$desktopTests = @(
    'electron/portal-session.test.ts',
    'electron/oauth-session-recovery.test.ts',
    'electron/preload-saas-account.test.ts',
    'electron/saas-account-workspace-access.test.ts',
    'electron/saas-workspace.test.ts',
    'electron/saas-release.test.ts',
    'src/store/saas-chat.test.ts',
    'src/store/saas-discovery.test.ts',
    'src/components/onboarding/index.test.tsx',
    'src/app/settings/settings-home.test.tsx',
    'src/app/settings/saas-account-settings.test.tsx',
    'src/app/settings/saas-billing.test.tsx',
    'src/app/settings/saas-catalog.test.tsx',
    'src/app/settings/use-settings-search.test.tsx',
    'src/app/command-palette/settings-destinations.test.ts',
    'src/app/shell/model-catalog-menu.test.tsx'
)

Write-Host 'M22 acceptance uses random test_<UUID> PostgreSQL databases, temporary Electron user data, synthetic accounts, and loopback model/CRM services.'
Write-Host 'The acceptance runner does not persist test reports, to keep transient test credentials out of artifacts.'

Push-Location $repoRoot
try {
    Write-Host 'Stage 1/3: Desktop login, managed model paths, Profile releases, and recovery UI'
    & pnpm.exe --dir apps/desktop exec vitest run @desktopTests
    if ($LASTEXITCODE -ne 0) { throw "Desktop regression failed with exit code $LASTEXITCODE" }

    Write-Host 'Stage 2/3: Desktop TypeScript validation'
    & pnpm.exe --dir apps/desktop run typecheck
    if ($LASTEXITCODE -ne 0) { throw "Desktop typecheck failed with exit code $LASTEXITCODE" }

    Write-Host 'Stage 3/3: Isolated API, migration, browser contract, real Electron, model billing, and connector acceptance'
    Push-Location $apiRoot
    try {
        & docker.exe compose --profile test up -d --wait postgres-test
        if ($LASTEXITCODE -ne 0) { throw "Test PostgreSQL startup failed with exit code $LASTEXITCODE" }

        & uv.exe run --locked --env-file .env python -m pytest -q -s tests
        if ($LASTEXITCODE -ne 0) { throw "SaaS acceptance failed with exit code $LASTEXITCODE" }
    } finally {
        Pop-Location
    }
} finally {
    Pop-Location
}

Write-Host 'M22 acceptance passed. Detailed test output was not persisted.'

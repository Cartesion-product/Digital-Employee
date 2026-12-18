$ErrorActionPreference = 'Stop'

$repo = Split-Path -Parent $PSScriptRoot
$api = Join-Path $repo 'saas/api'
$localEnvironment = Join-Path $api '.env.local'
$toolchain = Join-Path $env:LOCALAPPDATA 'Digital-Employee-dev/toolchain'
$nodeBin = Join-Path $toolchain 'node-v26.12.1-win-x64'

if (Test-Path -LiteralPath $nodeBin) {
    $env:Path = "$nodeBin;$env:Path"
}

if (-not (Test-Path -LiteralPath $localEnvironment)) {
    throw 'Missing saas/api/.env.local with the previously configured model endpoint and key.'
}

$settings = @{}
foreach ($line in Get-Content -LiteralPath $localEnvironment) {
    if ($line -match '^\s*(SAAS_MODEL_ORIGIN|SAAS_MODEL_KEY)\s*=\s*(.*?)\s*$') {
        $value = $Matches[2].Trim()
        if ($value.Length -ge 2 -and $value[0] -eq '"' -and $value[-1] -eq '"') {
            $value = $value.Substring(1, $value.Length - 2)
        } elseif ($value.Length -ge 2 -and $value[0] -eq "'" -and $value[-1] -eq "'") {
            $value = $value.Substring(1, $value.Length - 2)
        }
        $settings[$Matches[1]] = $value
    }
}

if (-not $settings['SAAS_MODEL_ORIGIN'] -or -not $settings['SAAS_MODEL_KEY']) {
    throw 'The local environment is missing the configured model endpoint or key.'
}

try {
    $endpoint = [Uri]::new($settings['SAAS_MODEL_ORIGIN'])
} catch {
    throw 'The configured model endpoint is not a valid URL.'
}

if ($endpoint.Scheme -ne 'https' -or -not $endpoint.DnsSafeHost.EndsWith('.maas.aliyuncs.com')) {
    throw 'This live acceptance runner only targets the configured Aliyun MaaS HTTPS endpoint.'
}

if (-not $env:SAAS_AGENT_PYTHON) {
    $candidate = 'D:\Anaconda_envs\envs\Digital-Employee\python.exe'
    if (Test-Path -LiteralPath $candidate) {
        $env:SAAS_AGENT_PYTHON = $candidate
    }
}
if (-not $env:SAAS_TEST_ELECTRON) {
    $candidate = Join-Path $toolchain 'electron-verified/electron.exe'
    if (Test-Path -LiteralPath $candidate) {
        $env:SAAS_TEST_ELECTRON = $candidate
    }
}
if (-not $env:HERMES_GIT_BASH_PATH) {
    $gitCommand = Get-Command git.exe -ErrorAction SilentlyContinue
    if ($gitCommand) {
        $gitRoot = Split-Path (Split-Path $gitCommand.Source)
        $candidate = Join-Path $gitRoot 'bin/bash.exe'
        if (Test-Path -LiteralPath $candidate) {
            $env:HERMES_GIT_BASH_PATH = $candidate
        }
    }
}
foreach ($required in @(
    @{ Name = 'Hermes Python'; Path = $env:SAAS_AGENT_PYTHON },
    @{ Name = 'verified Electron'; Path = $env:SAAS_TEST_ELECTRON },
    @{ Name = 'Git for Windows Bash'; Path = $env:HERMES_GIT_BASH_PATH }
)) {
    if (-not $required.Path -or -not (Test-Path -LiteralPath $required.Path)) {
        throw "M23 live Desktop acceptance requires $($required.Name)."
    }
}

try {
    Invoke-WebRequest -Uri 'http://127.0.0.1:5174' -TimeoutSec 4 | Out-Null
} catch {
    throw 'Keep start-desktop.cmd running. M23 acceptance reuses its local renderer on port 5174.'
}

$env:SAAS_MODEL_ORIGIN = $settings['SAAS_MODEL_ORIGIN']
$env:SAAS_MODEL_KEY = $settings['SAAS_MODEL_KEY']
$env:SAAS_M23_LIVE_MODEL_ACCEPTANCE = '1'

Push-Location $api
try {
    & uv run --locked --env-file .env python -m pytest -q -s tests/test_m23_live_provider.py
    if ($LASTEXITCODE -ne 0) {
        exit $LASTEXITCODE
    }
} finally {
    Pop-Location
}

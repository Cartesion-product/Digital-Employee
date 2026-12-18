# Only the API child reads the upstream credentials.
$ErrorActionPreference = 'Stop'
$apiDirectory = Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../saas/api')
$origin = 'http://127.0.0.1:8012'
function Test-ZerothApiReady {
    try {
        $health = Invoke-RestMethod -Uri "$origin/health/ready" -TimeoutSec 3
        $fulfillment = Invoke-RestMethod -Uri "$origin/health/fulfillment" -TimeoutSec 3
        $schema = Invoke-RestMethod -Uri "$origin/openapi.json" -TimeoutSec 3
        return ($health.status -eq 'ready' -and $fulfillment.status -eq 'enabled' -and
            $null -ne $schema.paths.'/api/v1/models'.get -and
            $null -ne $schema.paths.'/api/v1/memberships'.get)
    } catch {
        return $false
    }
}
if (Test-ZerothApiReady) { exit 0 }
$env:SAAS_FULFILLMENT_WORKER = '1'
$existingApi = $false
try {
    $existingHealth = Invoke-RestMethod -Uri "$origin/health/ready" -TimeoutSec 3
    $existingApi = $existingHealth.status -eq 'ready'
} catch { }
if ($existingApi) {
    throw 'The API is running without the membership fulfillment worker. Restart that API process, then run start-desktop.cmd again.'
}
$env:SAAS_PUBLIC_ORIGIN = $origin
$env:SAAS_SMTP_HOST = '127.0.0.1'
$env:SAAS_SMTP_PORT = '11025'
$env:SAAS_SMTP_STARTTLS = '0'
$command = Get-Command uv.exe -ErrorAction Stop
$arguments = @('run', '--locked', '--env-file', '.env', '--env-file', '.env.local',
    'python', '-m', 'uvicorn', 'saas_api.app:create_app', '--factory',
    '--host', '127.0.0.1', '--port', '8012', '--no-access-log')
$service = Start-Process -FilePath $command.Source -WorkingDirectory $apiDirectory.Path -ArgumentList $arguments -WindowStyle Hidden -PassThru
for ($attempt = 0; $attempt -lt 25; $attempt++) {
    Start-Sleep -Milliseconds 700
    if (Test-ZerothApiReady) { exit 0 }
    if ($service.HasExited) { break }
}
throw 'Zeroth AI API is not ready. Check PostgreSQL, migrations and port 8012.'

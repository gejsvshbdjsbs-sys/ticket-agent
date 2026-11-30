param(
    [string]$Python = '',
    [string]$CondaEnvironment = 'ticket-v1',
    [string]$HostName = '127.0.0.1',
    [ValidateRange(1, 65535)][int]$Port = 5000,
    [string]$EnvFile = (Join-Path $PSScriptRoot '..\.env'),
    [switch]$MockModel
)

$ErrorActionPreference = 'Stop'
if ($Python) {
    if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw 'Explicit Python environment missing. Check -Python.'
    }
    $Python = (Resolve-Path -LiteralPath $Python).Path
}
elseif (-not (Get-Command conda -ErrorAction SilentlyContinue)) {
    throw 'Conda not found. Open Anaconda PowerShell Prompt, or pass an explicit -Python path.'
}
$projectRoot = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
Push-Location -LiteralPath $projectRoot
try {
    if (Test-Path -LiteralPath $EnvFile -PathType Leaf) {
        . (Join-Path $PSScriptRoot 'Load-Env.ps1') -Path $EnvFile
    }
    if ($MockModel) {
        $serviceArguments = @('scripts/v1_acceptance.py', 'serve', '--mock-model', '--host', $HostName, '--port', $Port)
    }
    else {
        $serviceArguments = @('-m', 'flask', '--app', 'ticket_app:create_app', 'run', '--host', $HostName, '--port', $Port)
    }
    if ($Python) {
        & $Python @serviceArguments
    }
    else {
        & conda run --no-capture-output -n $CondaEnvironment python @serviceArguments
    }
    if ($LASTEXITCODE -ne 0) { throw "Service exited with code $LASTEXITCODE." }
}
finally { Pop-Location }

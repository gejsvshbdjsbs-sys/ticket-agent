param(
    [string]$Path = (Join-Path $PSScriptRoot '..\.env'),
    [switch]$Override
)

$ErrorActionPreference = 'Stop'
if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) {
    throw 'Configuration file missing. Copy .env.example to .env first.'
}
$entries = @{}
$lineNumber = 0
foreach ($line in Get-Content -LiteralPath $Path -Encoding UTF8) {
    $lineNumber++
    $clean = $line.Trim()
    if (-not $clean -or $clean.StartsWith('#')) { continue }
    if ($clean -notmatch '^([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$') {
        throw "Invalid configuration syntax at line $lineNumber. Expected KEY=VALUE."
    }
    $name = $Matches[1]
    $value = $Matches[2].Trim()
    if ($entries.ContainsKey($name)) { throw "Duplicate configuration name at line $lineNumber." }
    if ($value.StartsWith('"') -or $value.StartsWith("'")) {
        if ($value.Length -lt 2 -or $value.Substring($value.Length - 1) -ne $value.Substring(0, 1)) {
            throw "Unclosed configuration quote at line $lineNumber."
        }
        $value = $value.Substring(1, $value.Length - 2)
    }
    # Parse all lines before changing the environment. Values are literal:
    # no command execution, substitutions, escape expansion or inline comments.
    $entries[$name] = $value
}
foreach ($name in $entries.Keys) {
    if ($Override -or $null -eq [Environment]::GetEnvironmentVariable($name, 'Process')) {
        [Environment]::SetEnvironmentVariable($name, $entries[$name], 'Process')
    }
}
# Configuration is already loaded explicitly; avoid Flask's optional dotenv hint.
$env:FLASK_SKIP_DOTENV = '1'
Write-Host 'Configuration loaded (values hidden).'

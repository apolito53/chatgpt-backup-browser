$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
if (Get-Command py -ErrorAction SilentlyContinue) {
    & py -3 -m archive @args
} else {
    & python -m archive @args
}
if ($LASTEXITCODE -ne 0) {
    Write-Host "Install Python 3.11 or later with SQLite FTS5, then run this launcher again."
    Read-Host "Press Enter to close"
    exit 1
}

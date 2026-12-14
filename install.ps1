# offpilot installer for Windows (PowerShell).
#   irm https://raw.githubusercontent.com/muhammadaminadd/offpilot/main/install.ps1 | iex
$ErrorActionPreference = "Stop"

$Source = if ($env:OFFPILOT_SOURCE) { $env:OFFPILOT_SOURCE } else { "https://github.com/muhammadaminadd/offpilot/archive/refs/heads/main.zip" }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "==> Installing uv (Python package manager from astral.sh)" -ForegroundColor Cyan
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "==> Installing offpilot" -ForegroundColor Cyan
uv tool install --force --python 3.12 $Source
uv tool update-shell | Out-Null

Write-Host "==> Done. Open a new terminal and run:  offpilot" -ForegroundColor Green
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Host ""
    Write-Host "You also need a local model server. The easiest is Ollama:"
    Write-Host "  https://ollama.com/download   then:  ollama pull qwen2.5-coder:7b"
}

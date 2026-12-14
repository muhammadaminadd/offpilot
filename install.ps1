# kodchi installer for Windows (PowerShell).
#   irm https://raw.githubusercontent.com/muhammadaminadd/kodchi/main/install.ps1 | iex
$ErrorActionPreference = "Stop"

$Source = if ($env:KODCHI_SOURCE) { $env:KODCHI_SOURCE } else { "git+https://github.com/muhammadaminadd/kodchi" }

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Write-Host "==> Installing uv (Python package manager from astral.sh)" -ForegroundColor Cyan
    powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
}

Write-Host "==> Installing kodchi" -ForegroundColor Cyan
uv tool install --force --python 3.12 $Source
uv tool update-shell | Out-Null

Write-Host "==> Done. Open a new terminal and run:  kodchi" -ForegroundColor Green
if (-not (Get-Command ollama -ErrorAction SilentlyContinue)) {
    Write-Host ""
    Write-Host "You also need a local model server. The easiest is Ollama:"
    Write-Host "  https://ollama.com/download   then:  ollama pull qwen2.5-coder:7b"
}

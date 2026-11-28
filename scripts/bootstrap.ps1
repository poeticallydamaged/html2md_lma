<#
.SYNOPSIS
    Create .venv and install the project's dependencies into it.

.DESCRIPTION
    Safe to re-run: an existing .venv is reused. Pass -Runtime to install only
    the runtime dependencies instead of the development toolchain.

.EXAMPLE
    ./scripts/bootstrap.ps1
    ./scripts/bootstrap.ps1 -Runtime
#>
[CmdletBinding()]
param(
    [switch]$Runtime,
    [string]$VenvDir = ".venv",
    [string]$Python = "python"
)

$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$requirements = if ($Runtime) { "requirements.txt" } else { "requirements-dev.txt" }

if (-not (Test-Path $VenvDir)) {
    Write-Host "==> creating $VenvDir with $(& $Python --version)"
    & $Python -m venv $VenvDir
}

$py = Join-Path $VenvDir "Scripts/python.exe"
if (-not (Test-Path $py)) { $py = Join-Path $VenvDir "bin/python" }

Write-Host "==> installing $requirements"
& $py -m pip install --upgrade pip
& $py -m pip install -r $requirements

Write-Host "==> verifying"
& $py -m pip check
& $py -c "import bs4, lxml, markdownify; print('runtime imports OK')"

Write-Host ""
Write-Host "Done. Activate the environment with:"
Write-Host "    $VenvDir\Scripts\Activate.ps1"
Write-Host "Then run the app with:  python main.py"

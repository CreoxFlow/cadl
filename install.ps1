<#
.SYNOPSIS
    Installs CADL v9.0.0 CLI (`cadlc`), updates User PATH, and optionally installs the VS Code extension (.vsix).
.EXAMPLE
    .\install.ps1
    .\install.ps1 -SkipVsix
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "$env:USERPROFILE\cadl\bin",
    [switch]$SkipVsix
)

$ErrorActionPreference = "Stop"
$ScriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path

$CadlcSrc = Join-Path $ScriptDir "bin\cadlc.py"
if (-not (Test-Path $CadlcSrc)) {
    $CadlcSrc = Join-Path $ScriptDir "cadlc.py"
}
if (-not (Test-Path $CadlcSrc)) {
    throw "cadlc.py not found in bin\cadlc.py or next to install.ps1."
}

$VsixSrc = Join-Path $ScriptDir "editors\vscode\cadl-language-9.0.0.vsix"
if (-not (Test-Path $VsixSrc)) {
    $VsixSrc = Join-Path $ScriptDir "cadl-language-9.0.0.vsix"
}

Write-Host "Installing CADL v9.0.0 to $InstallDir ..." -ForegroundColor Cyan
New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null
Copy-Item -Path $CadlcSrc -Destination (Join-Path $InstallDir "cadlc.py") -Force

$CmdContent = @"
@echo off
setlocal
where python >nul 2>nul
if %ERRORLEVEL%==0 (
    python "%~dp0cadlc.py" %*
    exit /b %ERRORLEVEL%
)
where py >nul 2>nul
if %ERRORLEVEL%==0 (
    py -3 "%~dp0cadlc.py" %*
    exit /b %ERRORLEVEL%
)
echo [cadlc] Error: Python 3 not found on PATH. Install Python 3.10+ first. 1>&2
exit /b 1
"@
Set-Content -Path (Join-Path $InstallDir "cadlc.cmd") -Value $CmdContent -Encoding ASCII

$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not $UserPath) { $UserPath = "" }
$Parts = $UserPath -split ";" | Where-Object { $_ -ne "" }
if ($Parts -notcontains $InstallDir) {
    $NewPath = ($Parts + $InstallDir) -join ";"
    [Environment]::SetEnvironmentVariable("Path", $NewPath, "User")
    Write-Host "Added $InstallDir to User PATH." -ForegroundColor Green
} else {
    Write-Host "$InstallDir is already on User PATH." -ForegroundColor DarkGray
}
if (($env:Path -split ";") -notcontains $InstallDir) {
    $env:Path = "$InstallDir;$env:Path"
}

if (-not $SkipVsix -and (Test-Path $VsixSrc)) {
    $CodeCli = Get-Command code -ErrorAction SilentlyContinue
    if ($CodeCli) {
        Write-Host "Installing VS Code extension ($VsixSrc) ..." -ForegroundColor Cyan
        & $CodeCli.Source --install-extension $VsixSrc --force
    } else {
        Write-Host "VS Code CLI ('code') not found on PATH. Install $VsixSrc manually from Extensions -> Install from VSIX." -ForegroundColor Yellow
    }
}

Write-Host "`nRunning 'cadlc doctor'..." -ForegroundColor Cyan
& (Join-Path $InstallDir "cadlc.cmd") doctor
Write-Host "`nCADL v9.0.0 installation complete! Open a new terminal if 'cadlc' is not recognized yet." -ForegroundColor Green

<#
.SYNOPSIS
    One-line installer for CADL v9.0.0 (works both locally and via `irm https://raw.githubusercontent.com/CreoxFlow/cadl/main/install.ps1 | iex`).
.EXAMPLE
    irm https://raw.githubusercontent.com/CreoxFlow/cadl/main/install.ps1 | iex
    .\install.ps1
    .\install.ps1 -SkipVsix
#>
[CmdletBinding()]
param(
    [string]$InstallDir = "$env:USERPROFILE\cadl\bin",
    [string]$RepoRawBase = "https://raw.githubusercontent.com/CreoxFlow/cadl/main",
    [switch]$SkipVsix,
    [switch]$SkipAutoDeps
)

$ErrorActionPreference = "Stop"

function Refresh-SessionPath {
    $m = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $u = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = ($m, $u | Where-Object { $_ }) -join ";"
}

function Ensure-Command {
    param([string]$Name, [string]$WingetId, [string]$Label)
    if (Get-Command $Name -ErrorAction SilentlyContinue) { return $true }
    if ($SkipAutoDeps) { return $false }
    $wg = Get-Command winget -ErrorAction SilentlyContinue
    if (-not $wg) { return $false }
    Write-Host "Installing $Label via winget ($WingetId)..." -ForegroundColor Yellow
    & $wg.Source install --id $WingetId -e --accept-source-agreements --accept-package-agreements
    Refresh-SessionPath
    return [bool](Get-Command $Name -ErrorAction SilentlyContinue)
}

Write-Host "`n=== CADL v9.0.0 Installer ===" -ForegroundColor Cyan

# 1. Ensure Python 3 and GCC (MinGW-w64) are installed
$hasPy = (Get-Command python -ErrorAction SilentlyContinue) -or (Get-Command py -ErrorAction SilentlyContinue)
if (-not $hasPy) {
    $okPy = Ensure-Command -Name "python" -WingetId "Python.Python.3.12" -Label "Python 3.12"
    if (-not $okPy) {
        Write-Host "Warning: Python 3 not found. Install Python 3.10+ from https://python.org" -ForegroundColor Yellow
    }
}

$hasGcc = (Get-Command gcc -ErrorAction SilentlyContinue) -or (Get-Command clang -ErrorAction SilentlyContinue)
if (-not $hasGcc) {
    $okGcc = Ensure-Command -Name "gcc" -WingetId "BrechtSanders.WinLibs.POSIX.UCRT" -Label "MinGW-w64 GCC"
    if (-not $okGcc) {
        Write-Host "Warning: C compiler (gcc) not found on PATH. Install MinGW-w64 or restart your terminal after winget finishes." -ForegroundColor Yellow
    }
}

# 2. Locate local files or download directly from GitHub when piped via `irm ... | iex`
$ScriptDir = if ($MyInvocation.MyCommand.Path) { Split-Path -Parent $MyInvocation.MyCommand.Path } else { "" }
$CadlcDst = Join-Path $InstallDir "cadlc.py"
$VsixDst = Join-Path $InstallDir "cadl-language-9.0.0.vsix"

New-Item -ItemType Directory -Path $InstallDir -Force | Out-Null

$LocalCadlc = $null
if ($ScriptDir) {
    foreach ($cand in @((Join-Path $ScriptDir "bin\cadlc.py"), (Join-Path $ScriptDir "cadlc.py"))) {
        if (Test-Path $cand) { $LocalCadlc = $cand; break }
    }
}

if ($LocalCadlc) {
    Write-Host "Copying cadlc.py from $LocalCadlc ..." -ForegroundColor Cyan
    Copy-Item -Path $LocalCadlc -Destination $CadlcDst -Force
} else {
    $Url = "$RepoRawBase/bin/cadlc.py"
    Write-Host "Downloading cadlc.py from $Url ..." -ForegroundColor Cyan
    Invoke-WebRequest -Uri $Url -OutFile $CadlcDst -UseBasicParsing
}

# 3. Create cadlc.cmd shim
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

# 4. Idempotently add InstallDir to User PATH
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

# 5. Install VS Code extension (.vsix)
if (-not $SkipVsix) {
    $LocalVsix = $null
    if ($ScriptDir) {
        foreach ($cand in @((Join-Path $ScriptDir "editors\vscode\cadl-language-9.0.0.vsix"), (Join-Path $ScriptDir "cadl-language-9.0.0.vsix"))) {
            if (Test-Path $cand) { $LocalVsix = $cand; break }
        }
    }
    if ($LocalVsix) {
        Copy-Item -Path $LocalVsix -Destination $VsixDst -Force
    } else {
        try {
            Invoke-WebRequest -Uri "$RepoRawBase/editors/vscode/cadl-language-9.0.0.vsix" -OutFile $VsixDst -UseBasicParsing
        } catch {
            Write-Host "Skipped downloading VS Code .vsix ($($_.Exception.Message))." -ForegroundColor DarkGray
        }
    }

    if (Test-Path $VsixDst) {
        $CodeCli = Get-Command code -ErrorAction SilentlyContinue
        if (-not $CodeCli) {
            $DefaultCode = Join-Path $env:LOCALAPPDATA "Programs\Microsoft VS Code\bin\code.cmd"
            if (Test-Path $DefaultCode) { $CodeCli = @{ Source = $DefaultCode } }
        }
        if ($CodeCli) {
            Write-Host "Installing VS Code extension (syntax highlighting + snippets + LSP)..." -ForegroundColor Cyan
            & $CodeCli.Source --install-extension $VsixDst --force | Out-Null
            Write-Host "VS Code extension installed!" -ForegroundColor Green
        } else {
            Write-Host "VS Code CLI not found. To add editor support later, install: $VsixDst" -ForegroundColor Yellow
        }
    }
}

# 6. Verify toolchain
Write-Host "`nRunning 'cadlc doctor'..." -ForegroundColor Cyan
& (Join-Path $InstallDir "cadlc.cmd") doctor

Write-Host "`nCADL v9.0.0 is ready! Start coding in 10 seconds:" -ForegroundColor Green
Write-Host "  cadlc init hello_cadl && cd hello_cadl && cadlc run" -ForegroundColor White

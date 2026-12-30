#Requires -Version 5.1
<#
  CADL v10.0.0 One-Line Windows Installer
  Run: irm https://raw.githubusercontent.com/CreoxFlow/cadl/main/install.ps1 | iex
#>
$ErrorActionPreference = "Stop"

$RepoRaw     = "https://raw.githubusercontent.com/CreoxFlow/cadl/main"
$ReleaseUrl  = "https://github.com/CreoxFlow/cadl/releases/latest/download/cadlc-windows-x64.exe"
$CadlHome    = Join-Path $env:USERPROFILE "cadl"
$BinDir      = Join-Path $CadlHome "bin"
$LocalScript = if ($PSScriptRoot) { $PSScriptRoot } else { $null }

Write-Host ""
Write-Host "=== Installing CADL v10.0.0 Toolchain ===" -ForegroundColor Cyan
New-Item -ItemType Directory -Path $BinDir -Force | Out-Null

# 1. Install cadlc (prefer standalone native cadlc.exe — zero Python dependency!)
$InstalledStandalone = $false
$StandaloneExe = Join-Path $BinDir "cadlc.exe"
$LocalDistExe  = if ($LocalScript) { Join-Path $LocalScript "dist\cadlc-windows-x64.exe" } else { $null }

if ($LocalDistExe -and (Test-Path $LocalDistExe)) {
    Copy-Item $LocalDistExe $StandaloneExe -Force
    $InstalledStandalone = $true
    Write-Host "  [OK] Installed local standalone native cadlc.exe" -ForegroundColor Green
} else {
    try {
        Write-Host "  Checking for standalone native cadlc.exe release..." -ForegroundColor DarkGray
        Invoke-WebRequest -Uri $ReleaseUrl -OutFile $StandaloneExe -UseBasicParsing -ErrorAction Stop
        if ((Test-Path $StandaloneExe) -and (Get-Item $StandaloneExe).Length -gt 1048576) {
            $InstalledStandalone = $true
            Write-Host "  [OK] Downloaded standalone native cadlc.exe (zero Python dependency)" -ForegroundColor Green
        } else {
            Remove-Item $StandaloneExe -Force -ErrorAction SilentlyContinue
        }
    } catch {
        Remove-Item $StandaloneExe -Force -ErrorAction SilentlyContinue
    }
}

if (-not $InstalledStandalone) {
    Write-Host "  Standalone binary not yet published; installing cadlc.py + cadlc.cmd..." -ForegroundColor Yellow
    $LocalCadlcPy = if ($LocalScript) {
        if (Test-Path (Join-Path $LocalScript "bin\cadlc.py")) { Join-Path $LocalScript "bin\cadlc.py" }
        elseif (Test-Path (Join-Path $LocalScript "cadlc.py")) { Join-Path $LocalScript "cadlc.py" }
        else { $null }
    } else { $null }

    $DestCadlcPy = Join-Path $BinDir "cadlc.py"
    if ($LocalCadlcPy) {
        Copy-Item $LocalCadlcPy $DestCadlcPy -Force
        $LocalCompilerDir = Join-Path $LocalScript "compiler"
        if (Test-Path $LocalCompilerDir) { Copy-Item $LocalCompilerDir (Join-Path $CadlHome "compiler") -Recurse -Force }
    } else {
        Invoke-WebRequest -Uri "$RepoRaw/bin/cadlc.py" -OutFile $DestCadlcPy -UseBasicParsing
    }

    $CmdShim = "@echo off`r`npython `"%~dp0cadlc.py`" %*`r`n"
    Set-Content -Path (Join-Path $BinDir "cadlc.cmd") -Value $CmdShim -Encoding ASCII

    if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
        if (Get-Command winget -ErrorAction SilentlyContinue) {
            Write-Host "  Installing Python 3 via winget..." -ForegroundColor Yellow
            winget install -e --id Python.Python.3.12 --accept-source-agreements --accept-package-agreements
        } else {
            Write-Host "  [WARN] Python 3 not found on PATH. Install Python 3 or build standalone cadlc.exe." -ForegroundColor Yellow
        }
    }
} else {
    # Remove legacy cadlc.cmd shim if standalone cadlc.exe is installed
    Remove-Item (Join-Path $BinDir "cadlc.cmd") -Force -ErrorAction SilentlyContinue
}

# 2. Ensure C compiler (MinGW-w64 GCC) is available
$GccFound = (Get-Command gcc -ErrorAction SilentlyContinue) -or (Get-Command clang -ErrorAction SilentlyContinue)
if (-not $GccFound -and (Test-Path "C:\winlibs\mingw64\bin\gcc.exe")) {
    $env:Path = "C:\winlibs\mingw64\bin;$env:Path"
    $GccFound = $true
}
if (-not $GccFound) {
    if (Get-Command winget -ErrorAction SilentlyContinue) {
        Write-Host "  Installing MinGW-w64 GCC (WinLibs) via winget..." -ForegroundColor Yellow
        winget install -e --id BrechtSanders.WinLibs.POSIX.UCRT --accept-source-agreements --accept-package-agreements
    } else {
        Write-Host "  [WARN] gcc/clang not found. Install MinGW-w64 (WinLibs) to compile native binaries." -ForegroundColor Yellow
    }
}

# 3. Add %USERPROFILE%\cadl\bin to User PATH
$UserPath = [Environment]::GetEnvironmentVariable("Path", "User")
if (-not $UserPath) { $UserPath = "" }
if ($UserPath.Split(";") -notcontains $BinDir) {
    $NewPath = if ($UserPath) { "$UserPath;$BinDir" } else { $BinDir }
    [Environment]::SetEnvironmentVariable("Path", $NewPath, "User")
    Write-Host "  [OK] Added $BinDir to User PATH" -ForegroundColor Green
}
if ($env:Path.Split(";") -notcontains $BinDir) {
    $env:Path = "$BinDir;$env:Path"
}

# 4. Detect VS Code (for .vsix install + .cadl file association)
$CodeExe = @(
    "$env:LOCALAPPDATA\Programs\Microsoft VS Code\Code.exe",
    "C:\Program Files\Microsoft VS Code\Code.exe"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

$CodeCmd = @(
    "$env:LOCALAPPDATA\Programs\Microsoft VS Code\bin\code.cmd",
    "C:\Program Files\Microsoft VS Code\bin\code.cmd"
) | Where-Object { Test-Path $_ } | Select-Object -First 1

# 5. Convert cadl_icon.png -> cadl.ico (pure PowerShell, zero Python needed) & register CADL.File ProgID
try {
    $IconPng = Join-Path $CadlHome "cadl_icon.png"
    $IconIco = Join-Path $CadlHome "cadl.ico"
    $LocalIcon = if ($LocalScript -and (Test-Path (Join-Path $LocalScript "assets\cadl_icon.png"))) {
        Join-Path $LocalScript "assets\cadl_icon.png"
    } else { $null }

    if ($LocalIcon) {
        Copy-Item $LocalIcon $IconPng -Force
    } else {
        Invoke-WebRequest -Uri "$RepoRaw/assets/cadl_icon.png" -OutFile $IconPng -UseBasicParsing
    }

    if (Test-Path $IconPng) {
        [byte[]]$pngBytes = [System.IO.File]::ReadAllBytes($IconPng)
        $len = $pngBytes.Length
        # Build 22-byte Windows ICO header wrapping 256x256 PNG
        $ms = New-Object System.IO.MemoryStream
        $bw = New-Object System.IO.BinaryWriter($ms)
        $bw.Write([UInt16]0)   # reserved
        $bw.Write([UInt16]1)   # type = ICO
        $bw.Write([UInt16]1)   # count = 1
        $bw.Write([byte]0)     # width = 256
        $bw.Write([byte]0)     # height = 256
        $bw.Write([byte]0)     # colors
        $bw.Write([byte]0)     # reserved
        $bw.Write([UInt16]1)   # planes
        $bw.Write([UInt16]32)  # bpp
        $bw.Write([UInt32]$len)
        $bw.Write([UInt32]22)  # offset
        $bw.Write($pngBytes)
        $bw.Flush()
        [System.IO.File]::WriteAllBytes($IconIco, $ms.ToArray())
        $bw.Dispose()
        $ms.Dispose()

        $OpenApp  = if ($CodeExe) { $CodeExe } else { "$env:WINDIR\System32\notepad.exe" }
        $AppLabel = if ($CodeExe) { "CADL (VS Code)" } else { "CADL Source File" }

        New-Item -Path "HKCU:\Software\Classes\.cadl\OpenWithProgids" -Force | Out-Null
        Set-ItemProperty -Path "HKCU:\Software\Classes\.cadl" -Name "(Default)" -Value "CADL.File"
        New-ItemProperty -Path "HKCU:\Software\Classes\.cadl\OpenWithProgids" -Name "CADL.File" -PropertyType String -Value "" -Force | Out-Null

        New-Item -Path "HKCU:\Software\Classes\CADL.File\DefaultIcon" -Force | Out-Null
        New-Item -Path "HKCU:\Software\Classes\CADL.File\shell\open\command" -Force | Out-Null
        New-Item -Path "HKCU:\Software\Classes\CADL.File\Application" -Force | Out-Null

        Set-ItemProperty -Path "HKCU:\Software\Classes\CADL.File" -Name "(Default)" -Value "CADL Source File"
        Set-ItemProperty -Path "HKCU:\Software\Classes\CADL.File\DefaultIcon" -Name "(Default)" -Value "`"$IconIco`",0"
        Set-ItemProperty -Path "HKCU:\Software\Classes\CADL.File\shell\open" -Name "FriendlyAppName" -Value $AppLabel
        Set-ItemProperty -Path "HKCU:\Software\Classes\CADL.File\shell\open\command" -Name "(Default)" -Value "`"$OpenApp`" `"%1`""
        Set-ItemProperty -Path "HKCU:\Software\Classes\CADL.File\Application" -Name "ApplicationName" -Value $AppLabel
        Set-ItemProperty -Path "HKCU:\Software\Classes\CADL.File\Application" -Name "ApplicationIcon" -Value "`"$IconIco`",0"

        # Cleanly notify Windows Explorer to refresh file icons (no Explorer restart / no flicker)
        if (-not ("CadlShellNotify" -as [type])) {
            Add-Type -TypeDefinition 'using System; using System.Runtime.InteropServices; public class CadlShellNotify { [DllImport("shell32.dll")] public static extern void SHChangeNotify(int id, int f, IntPtr a, IntPtr b); }'
        }
        [CadlShellNotify]::SHChangeNotify(0x08000000, 0, [IntPtr]::Zero, [IntPtr]::Zero)
        Write-Host "  [OK] Registered .cadl file icon ($IconIco) -> $AppLabel" -ForegroundColor Green
    }
} catch {
    Write-Host "  [WARN] Skipped .cadl icon registration: $($_.Exception.Message)" -ForegroundColor Yellow
}

# 6. Install VS Code extension if VS Code is available
if ($CodeCmd) {
    try {
        $VsixPath = $null
        if ($LocalScript) {
            $LocalVsix = Get-ChildItem (Join-Path $LocalScript "editors\vscode\*.vsix") -ErrorAction SilentlyContinue | Select-Object -First 1
            if ($LocalVsix) { $VsixPath = $LocalVsix.FullName }
        }
        if (-not $VsixPath) {
            $VsixPath = Join-Path $env:TEMP "cadl-language.vsix"
            Invoke-WebRequest -Uri "$RepoRaw/editors/vscode/cadl-language-9.0.0.vsix" -OutFile $VsixPath -UseBasicParsing
        }
        & $CodeCmd --install-extension $VsixPath --force | Out-Null
        Write-Host "  [OK] Installed CADL VS Code extension" -ForegroundColor Green
    } catch {
        Write-Host "  [WARN] Could not auto-install VS Code extension: $($_.Exception.Message)" -ForegroundColor Yellow
    }
}

Write-Host ""
Write-Host "Running 'cadlc doctor'..." -ForegroundColor Cyan
if ($InstalledStandalone) {
    & $StandaloneExe doctor
} else {
    & (Join-Path $BinDir "cadlc.cmd") doctor
}
Write-Host ""
Write-Host "CADL installed! Open a new terminal and run: cadlc new my_game" -ForegroundColor Green

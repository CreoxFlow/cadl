# CADL v15.0.0 One-Click Build, Bundled-TCC Installer & GitHub Release Script
# Run from: C:\Users\lester\Desktop\CADL\cadl
$ErrorActionPreference = "Stop"

New-Item -ItemType Directory -Force .\dist | Out-Null

# 0. Ensure TinyCC x64 is present for zero-dependency cadl-setup.exe
if (-not (Test-Path .\tools\tcc\tcc.exe)) {
    Write-Host "`n[0/5] Downloading Windows x64 TinyCC from GitHub mirror..." -ForegroundColor Cyan
    Invoke-WebRequest -Uri "https://github.com/phoenixthrush/Tiny-C-Compiler/releases/download/0.9.27-win64/tcc-0.9.27-win64-bin.zip" -OutFile "$env:TEMP\tcc-win64.zip"
    Expand-Archive -Path "$env:TEMP\tcc-win64.zip" -DestinationPath ".\tools" -Force
}

Write-Host "`n[1/5] Rebuilding self-hosted native compiler v15.0.0 (Stage-1 -> Stage-2)..." -ForegroundColor Cyan
.\cadlc_native.exe build compiler_cadl\main.cadl -o cadlc_stage1.exe --no-cache
if ($LASTEXITCODE -ne 0) { throw "Stage-1 build failed" }
.\cadlc_stage1.exe build compiler_cadl\main.cadl -o cadlc_native.exe --no-cache
if ($LASTEXITCODE -ne 0) { throw "Stage-2 build failed" }
.\cadlc_native.exe --version
if (Test-Path "$env:USERPROFILE\cadl\bin") {
    Copy-Item .\cadlc_native.exe "$env:USERPROFILE\cadl\bin\cadlc_native.exe" -Force
    Copy-Item .\compiler_cadl\runtime_c99.h "$env:USERPROFILE\cadl\bin\runtime_c99.h" -Force
}

Write-Host "`n[2/5] Building standalone Windows installer (cadl-setup.exe with bundled TinyCC)..." -ForegroundColor Cyan
if (Test-Path .\tools\tcc\tcc.exe) {
    python tools\build_windows_installer.py --native-exe .\cadlc_native.exe --tcc-dir .\tools\tcc --out .\dist\cadl-setup.exe
} else {
    python tools\build_windows_installer.py --native-exe .\cadlc_native.exe --out .\dist\cadl-setup.exe
}
if ($LASTEXITCODE -ne 0) { throw "Failed to build cadl-setup.exe" }
Copy-Item .\cadlc_native.exe .\dist\cadlc_native.exe -Force

Write-Host "`n[3/5] Running ALL 8 CADL v15.0.0 verification suites..." -ForegroundColor Cyan
$suites = @(
    "tests\18_v13_bootstrap\run_v13_3c_bootstrap.py",
    "tests\19_v14_selfhost_parity\run_v14a_tests.py",
    "tests\20_v14_web_wasm\run_v14b_web_tests.py",
    "tests\21_v14_project_pkg\run_v14c_project_tests.py",
    "tests\22_v15_math_soa\run_v15a_tests.py",
    "tests\23_v15_shaders\run_v15b_tests.py",
    "tests\24_v15_persist_debug\run_v15c_tests.py",
    "tests\25_v15_meadow_v2\run_v15d_tests.py"
)
foreach ($s in $suites) {
    python $s
    if ($LASTEXITCODE -ne 0) { throw "Verification suite failed: $s" }
}

Write-Host "`n[4/5] Committing & tagging v15.0.0 in git..." -ForegroundColor Cyan
git add -A
$hasChanges = (git status --porcelain)
if ($hasChanges) {
    git commit -m "CADL v15.0.0: First-class math & auto-SIMD SoA, unified GLSL shaders, @persist rewind & Sunlit Meadow v2"
}
git pull --rebase origin main
git tag -f v15.0.0
git push origin main
git push origin v15.0.0 --force

Write-Host "`n[5/5] Publishing GitHub Release v15.0.0 with cadl-setup.exe & cadlc_native.exe..." -ForegroundColor Cyan
if (Get-Command gh -ErrorAction SilentlyContinue) {
    $relExists = $false
    try { gh release view v15.0.0 *> $null; $relExists = $true } catch { $relExists = $false }
    if ($relExists) {
        gh release upload v15.0.0 .\dist\cadl-setup.exe .\dist\cadlc_native.exe --clobber
        gh release edit v15.0.0 --title "CADL v15.0.0 — Peak Native 3D Game-Dev Edition" --notes-file .\RELEASE_NOTES_v15.md
    } else {
        gh release create v15.0.0 .\dist\cadl-setup.exe .\dist\cadlc_native.exe --title "CADL v15.0.0 — Peak Native 3D Game-Dev Edition" --notes-file .\RELEASE_NOTES_v15.md
    }
    Write-Host "`nSUCCESS! CADL v15.0.0 is LIVE on GitHub!" -ForegroundColor Green
} else {
    Write-Host "gh CLI not found; upload dist\cadl-setup.exe and dist\cadlc_native.exe manually to tag v15.0.0." -ForegroundColor Yellow
}

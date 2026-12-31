# CADL v14.5.0 One-Click Build, Bundled-TCC Installer & GitHub Release Script
# Run from: C:\Users\lester\Desktop\CADL\cadl
$ErrorActionPreference = "Stop"

New-Item -ItemType Directory -Force .\dist | Out-Null

Write-Host "`n[1/5] Rebuilding self-hosted native compiler v14.5.0 (Stage-1 -> Stage-2)..." -ForegroundColor Cyan
cadlc build compiler_cadl\main.cadl -o cadlc_stage1.exe --no-cache
.\cadlc_stage1.exe build compiler_cadl\main.cadl -o cadlc_native.exe --no-cache
Copy-Item .\cadlc_native.exe "$env:USERPROFILE\cadl\bin\cadlc_native.exe" -Force
Copy-Item .\compiler_cadl\runtime_c99.h "$env:USERPROFILE\cadl\bin\runtime_c99.h" -Force

Write-Host "`n[2/5] Building standalone Windows installer (cadl-setup.exe)..." -ForegroundColor Cyan
if (Test-Path .\tools\tcc\tcc.exe) {
    Write-Host "  Found tools\tcc\tcc.exe - bundling TinyCC inside cadl-setup.exe (zero-dependency mode!)" -ForegroundColor Green
    python tools\build_windows_installer.py --native-exe .\cadlc_native.exe --tcc-dir .\tools\tcc --out .\dist\cadl-setup.exe
} else {
    Write-Host "  Note: tools\tcc\tcc.exe not found - building slim installer (GCC/winget mode)." -ForegroundColor Yellow
    python tools\build_windows_installer.py --native-exe .\cadlc_native.exe --out .\dist\cadl-setup.exe
}
if ($LASTEXITCODE -ne 0) { throw 'Failed to build cadl-setup.exe' }
Copy-Item .\cadlc_native.exe .\dist\cadlc_native.exe -Force

Write-Host "`n[3/5] Running CADL v14.5 verification suites (bootstrap + v14A + v14B + v14C)..." -ForegroundColor Cyan
python tests\18_v13_bootstrap\run_v13_3c_bootstrap.py
python tests\19_v14_selfhost_parity\run_v14a_tests.py
python tests\20_v14_web_wasm\run_v14b_web_tests.py
python tests\21_v14_project_pkg\run_v14c_project_tests.py

Write-Host "`n[4/5] Committing & tagging v14.5.0 in git..." -ForegroundColor Cyan
git add -A
$hasChanges = (git status --porcelain)
if ($hasChanges) {
    git commit -m "CADL v14.5.0: Zero-dependency bundled TinyCC fallback for cadlc_native & cadl-setup.exe"
}
git pull --rebase origin main
git tag -f v14.5.0
git push origin main
git push origin v14.5.0 --force

Write-Host "`n[5/5] Publishing GitHub Release v14.5.0 with cadl-setup.exe & cadlc_native.exe..." -ForegroundColor Cyan
if (Get-Command gh -ErrorAction SilentlyContinue) {
    $relExists = $false
    try { gh release view v14.5.0 *> $null; $relExists = $true } catch { $relExists = $false }
    if ($relExists) {
        gh release upload v14.5.0 .\dist\cadl-setup.exe .\dist\cadlc_native.exe --clobber
        gh release edit v14.5.0 --title "CADL v14.5.0 - Zero-Dependency Bundled TinyCC Update" --notes-file .\RELEASE_NOTES_v14_5.md
    } else {
        gh release create v14.5.0 .\dist\cadl-setup.exe .\dist\cadlc_native.exe `
            --title "CADL v14.5.0 - Zero-Dependency Bundled TinyCC Update" `
            --notes-file .\RELEASE_NOTES_v14_5.md
    }
    Write-Host "`nDONE! Release live at: https://github.com/CreoxFlow/cadl/releases/tag/v14.5.0" -ForegroundColor Green
} else {
    Write-Host "`nGitHub CLI (gh) not found. Upload .\dist\cadl-setup.exe and .\dist\cadlc_native.exe manually at:" -ForegroundColor Yellow
    Write-Host "  https://github.com/CreoxFlow/cadl/releases/new?tag=v14.5.0" -ForegroundColor Yellow
}

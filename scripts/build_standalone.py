#!/usr/bin/env python3
"""CADL v10.0.0 Standalone Native Compiler Builder (zero Python dependency for end users).

Packages `cadlc.py` into a single-file native executable (`cadlc.exe` on Windows, `cadlc` on
Linux/macOS), embeds the CADL icon on Windows, runs post-build smoke tests, and emits SHA-256.

Usage:
    python scripts/build_standalone.py [--cadlc path/to/cadlc.py] [--out-dir dist] [--backend pyinstaller|nuitka]
"""
import argparse
import hashlib
import os
import platform
import shutil
import struct
import subprocess
import sys
import tempfile


def png_to_ico(png_path: str, ico_path: str) -> bool:
    if not os.path.isfile(png_path):
        return False
    with open(png_path, "rb") as f:
        png = f.read()
    if png[:8] != b"\x89PNG\r\n\x1a\n":
        return False
    w, h = struct.unpack(">II", png[16:24])
    wb = 0 if w >= 256 else w
    hb = 0 if h >= 256 else h
    ico = struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", wb, hb, 0, 0, 1, 32, len(png), 22) + png
    os.makedirs(os.path.dirname(os.path.abspath(ico_path)), exist_ok=True)
    with open(ico_path, "wb") as f:
        f.write(ico)
    return True


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def platform_artifact_name() -> str:
    sys_name = platform.system().lower()
    mach = platform.machine().lower()
    arch = "arm64" if mach in ("arm64", "aarch64") else "x64"
    if sys_name == "windows":
        return f"cadlc-windows-{arch}.exe"
    if sys_name == "darwin":
        return f"cadlc-macos-{arch}"
    return f"cadlc-linux-{arch}"


def smoke_test(bin_path: str) -> None:
    print(f"\n[smoke] Running: {bin_path} doctor")
    r = subprocess.run([bin_path, "doctor"], capture_output=True, text=True)
    print(r.stdout.strip())
    if r.returncode != 0:
        print(r.stderr, file=sys.stderr)
        sys.exit(r.returncode)

    with tempfile.TemporaryDirectory(prefix="cadlc_standalone_smoke_") as tmp:
        src = os.path.join(tmp, "hello.cadl")
        with open(src, "w", encoding="utf-8") as f:
            f.write('fn main() { let x: i32 = 21 * 2; println(f"standalone-ok:{x}"); }\n')
        r2 = subprocess.run([bin_path, "run", src, "--no-cache"], capture_output=True, text=True)
        if r2.returncode != 0 or "standalone-ok:42" not in r2.stdout:
            print("[smoke] FAILED running compiled CADL program!", file=sys.stderr)
            print(r2.stdout, r2.stderr, file=sys.stderr)
            sys.exit(1)
    print("[smoke] PASS: standalone native cadlc compiled & executed CADL program cleanly!")


def main():
    ap = argparse.ArgumentParser(description="Build standalone native cadlc binary")
    ap.add_argument("--cadlc", default=None, help="Path to cadlc.py")
    ap.add_argument("--icon", default=None, help="Path to cadl_icon.png")
    ap.add_argument("--out-dir", default="dist", help="Output directory")
    ap.add_argument("--backend", choices=("pyinstaller", "nuitka"), default="pyinstaller")
    ap.add_argument("--skip-smoke", action="store_true")
    args = ap.parse_args()

    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(here)
    cadlc_py = args.cadlc or (
        os.path.join(root, "bin", "cadlc.py")
        if os.path.isfile(os.path.join(root, "bin", "cadlc.py"))
        else os.path.join(root, "cadlc.py")
    )
    if not os.path.isfile(cadlc_py):
        print(f"Error: cadlc.py not found at {cadlc_py}", file=sys.stderr)
        sys.exit(1)

    icon_png = args.icon or os.path.join(root, "assets", "cadl_icon.png")
    out_dir = os.path.abspath(args.out_dir)
    os.makedirs(out_dir, exist_ok=True)

    ico_path = os.path.join(out_dir, "cadl.ico")
    has_ico = png_to_ico(icon_png, ico_path)

    ext = ".exe" if os.name == "nt" else ""
    raw_bin = os.path.join(out_dir, f"cadlc{ext}")

    with tempfile.TemporaryDirectory(prefix="cadlc_build_") as work:
        if args.backend == "pyinstaller":
            cmd = [
                sys.executable, "-m", "PyInstaller",
                "--onefile", "--console", "--clean", "--noconfirm",
                "--name", "cadlc",
                "--distpath", out_dir,
                "--workpath", os.path.join(work, "build"),
                "--specpath", work,
                "--paths", root,
                "--collect-submodules", "compiler",
            ]
            if has_ico and os.name == "nt":
                cmd += ["--icon", ico_path]
            cmd.append(cadlc_py)
        else:
            cmd = [
                sys.executable, "-m", "nuitka",
                "--onefile", "--assume-yes-for-downloads",
                f"--output-dir={out_dir}",
                f"--output-filename=cadlc{ext}",
                "--include-package=compiler",
            ]
            if has_ico and os.name == "nt":
                cmd.append(f"--windows-icon-from-ico={ico_path}")
            cmd.append(cadlc_py)

        print("[build]", " ".join(cmd))
        res = subprocess.run(cmd)
        if res.returncode != 0:
            print(
                f"Build failed. Ensure {args.backend} is installed (pip install {args.backend}).",
                file=sys.stderr,
            )
            sys.exit(res.returncode)

    if not os.path.isfile(raw_bin):
        print(f"Expected output binary missing: {raw_bin}", file=sys.stderr)
        sys.exit(1)

    release_name = platform_artifact_name()
    release_bin = os.path.join(out_dir, release_name)
    shutil.copy2(raw_bin, release_bin)

    digest = sha256_file(release_bin)
    with open(release_bin + ".sha256", "w", encoding="utf-8") as sf:
        sf.write(f"{digest}  {release_name}\n")

    size_mb = os.path.getsize(release_bin) / (1024.0 * 1024.0)
    print(f"\n[done] Built {release_bin} ({size_mb:.2f} MB)")
    print(f"       SHA-256: {digest}")

    if not args.skip_smoke:
        smoke_test(release_bin)


if __name__ == "__main__":
    main()

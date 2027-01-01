#!/usr/bin/env python3
"""CADL v16.1.0 Verification Suite — cadlc new <name> --template game."""

import platform
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
IS_WIN = platform.system() == "Windows"
CADLC = ROOT / ("cadlc_native.exe" if IS_WIN else "cadlc_native")


def run(cmd, cwd):
    p = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError(
            f"Command failed ({p.returncode}): {' '.join(cmd)}\nSTDOUT:\n{p.stdout}\nSTDERR:\n{p.stderr}"
        )
    return p


def main():
    assert CADLC.exists(), f"Missing native compiler: {CADLC}"
    print("[v16.1] Testing 'cadlc new my_game --template game' end-to-end...")

    ver = run([str(CADLC), "version"], cwd=ROOT).stdout.strip()
    assert ("v16.1" in ver or "v17." in ver), f"Expected v16.1+/v17.x in version banner, got: {ver}"
    print(f"  [OK] Compiler version: {ver}")

    with tempfile.TemporaryDirectory(prefix="cadl_v16_1_tmpl_", ignore_cleanup_errors=True) as td:
        td_path = Path(td)
        res_new = run([str(CADLC), "new", "my_game", "--template", "game"], cwd=td_path)
        assert "template: game" in res_new.stdout, res_new.stdout

        proj = td_path / "my_game"
        toml_txt = (proj / "cadl.toml").read_text(encoding="utf-8")
        for dep in ("cadl-input", "cadl-camera", "cadl-scene", "cadl-save", "cadl-tween", "cadl-particles"):
            assert dep in toml_txt, f"Missing {dep} in generated cadl.toml"
        assert (proj / "src" / "main.cadl").exists()
        assert (proj / "tests" / "test_game.cadl").exists()
        print("  [OK] Generated my_game/ with all 6 game-loop packages")

        res_run = run([str(CADLC), "run", "--no-cache"], cwd=proj)
        print("  " + res_run.stdout.strip().replace("\n", "\n  "))
        assert "[my_game] Game loop ready!" in res_run.stdout
        assert "scene=Gameplay" in res_run.stdout
        assert "score=100" in res_run.stdout
        assert (proj / "save_slot_1.json").exists(), "Expected save_slot_1.json from cadl-save"
        print("  [OK] Built & ran generated game loop + verified save_slot_1.json")

        res_test = run([str(CADLC), "test", "--no-cache"], cwd=proj)
        assert res_test.returncode == 0
        print("  [OK] Generated tests/test_game.cadl passed via 'cadlc test'")

    print("PASS: CADL v16.1.0 Game Starter Template (cadlc new my_game --template game)")


if __name__ == "__main__":
    main()

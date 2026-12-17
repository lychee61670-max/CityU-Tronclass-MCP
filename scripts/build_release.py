"""Build sdist + wheel artifacts, generate SHA256SUMS.txt, and verify isolated wheel install."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import venv
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_artifacts(dist_dir: Path) -> list[Path]:
    if dist_dir.exists():
        shutil.rmtree(dist_dir)
    dist_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [sys.executable, "-m", "build", "--sdist", "--wheel", "--outdir", str(dist_dir), str(ROOT)],
        check=True,
    )
    artifacts = sorted(
        [p for p in dist_dir.iterdir() if p.is_file() and p.name != "SHA256SUMS.txt"],
        key=lambda p: p.name,
    )
    if not artifacts:
        raise RuntimeError("No build artifacts produced in dist/")
    lines = [f"{_sha256(item)}  {item.name}" for item in artifacts]
    sums_path = dist_dir / "SHA256SUMS.txt"
    sums_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return artifacts


def verify_checksums(dist_dir: Path) -> None:
    sums_path = dist_dir / "SHA256SUMS.txt"
    if not sums_path.exists():
        raise FileNotFoundError(f"Missing {sums_path}")
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        expected_hash, filename = line.split(None, 1)
        target = dist_dir / filename.strip()
        if not target.is_file():
            raise FileNotFoundError(f"Missing artifact referenced in SHA256SUMS.txt: {target}")
        actual_hash = _sha256(target)
        if actual_hash != expected_hash:
            raise AssertionError(
                f"Checksum mismatch for {filename}: expected {expected_hash}, got {actual_hash}"
            )
    print(f"Verified SHA256SUMS.txt in {dist_dir}")


def verify_isolated_wheel_install(dist_dir: Path) -> None:
    wheels = sorted(dist_dir.glob("*.whl"))
    if not wheels:
        raise FileNotFoundError(f"No .whl found in {dist_dir}")
    wheel_path = wheels[0]

    with tempfile.TemporaryDirectory(prefix="cityu-wheel-verify-") as tmp:
        tmp_path = Path(tmp)
        venv_dir = tmp_path / "venv"
        mcp_home = tmp_path / "mcp_home"
        mcp_home.mkdir(parents=True, exist_ok=True)

        venv.EnvBuilder(with_pip=True).create(venv_dir)
        bin_dir = venv_dir / ("Scripts" if sys.platform == "win32" else "bin")
        py_exe = bin_dir / ("python.exe" if sys.platform == "win32" else "python")
        cli_exe = bin_dir / ("cityu-tronclass-mcp.exe" if sys.platform == "win32" else "cityu-tronclass-mcp")
        alias_exe = bin_dir / ("cityu-mcp.exe" if sys.platform == "win32" else "cityu-mcp")

        subprocess.run([str(py_exe), "-m", "pip", "install", "--quiet", str(wheel_path)], check=True)

        env = os.environ.copy()
        env["CITYU_TRONCLASS_MCP_HOME"] = str(mcp_home)
        env["CITYU_TRONCLASS_MCP_DISABLE_KEYRING"] = "1"

        v1 = subprocess.run([str(cli_exe), "--version"], capture_output=True, text=True, check=True, env=env)
        v2 = subprocess.run([str(alias_exe), "--version"], capture_output=True, text=True, check=True, env=env)
        status_proc = subprocess.run(
            [str(cli_exe), "status"], capture_output=True, text=True, check=True, env=env
        )
        doc_proc = subprocess.run(
            [str(cli_exe), "doctor"], capture_output=True, text=True, check=True, env=env
        )

        status_json = json.loads(status_proc.stdout)
        doc_json = json.loads(doc_proc.stdout)
        assert status_json["ok"] is True
        assert doc_json["ok"] is True
        assert v1.stdout.strip()
        assert v2.stdout.strip()
        print(f"Verified isolated wheel install: {v1.stdout.strip()} ({wheel_path.name})")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build and verify CityU-Tronclass-MCP release artifacts.")
    parser.add_argument("--dist-dir", default=str(ROOT / "dist"))
    parser.add_argument("--verify-checksums", action="store_true")
    parser.add_argument("--verify-install", action="store_true")
    args = parser.parse_args(argv)

    dist_dir = Path(args.dist_dir).resolve()
    artifacts = build_artifacts(dist_dir)
    for item in artifacts:
        print(f"Built {item.name} ({item.stat().st_size} bytes)")
    if args.verify_checksums:
        verify_checksums(dist_dir)
    if args.verify_install:
        verify_isolated_wheel_install(dist_dir)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

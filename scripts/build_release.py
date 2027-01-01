"""Build sdist + wheel artifacts, verify version consistency, SHA256SUMS.txt, sdist/wheel installs, and MCP stdio handshake."""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import queue
import re
import runpy
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import tomllib
import venv
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_version_consistency(expected_tag: str = "") -> str:
    pyproject_data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    pyproject_version = str(pyproject_data["project"]["version"]).strip()

    init_text = (ROOT / "src" / "cityu_tronclass_mcp" / "__init__.py").read_text(encoding="utf-8")
    init_match = re.search(r'__version__\s*=\s*["\']([^"\']+)["\']', init_text)
    if not init_match:
        raise RuntimeError("Could not locate __version__ in src/cityu_tronclass_mcp/__init__.py")
    init_version = init_match.group(1).strip()

    compose_text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    compose_match = re.search(r"image:\s*cityu-tronclass-mcp:([^\s]+)", compose_text)
    compose_version = compose_match.group(1).strip() if compose_match else ""

    if not (pyproject_version == init_version == compose_version):
        raise AssertionError(
            "Version mismatch across repository files: "
            f"pyproject.toml={pyproject_version!r}, __init__.py={init_version!r}, "
            f"docker-compose.yml={compose_version!r}"
        )

    cleaned_tag = expected_tag.strip()
    if cleaned_tag.startswith("refs/tags/"):
        cleaned_tag = cleaned_tag[len("refs/tags/") :]
    if cleaned_tag:
        tag_version = cleaned_tag[1:] if cleaned_tag.startswith("v") else cleaned_tag
        if tag_version != pyproject_version:
            raise AssertionError(
                f"Git tag {cleaned_tag!r} does not match package version {pyproject_version!r}"
            )
    print(f"Verified version consistency: {pyproject_version}")
    return pyproject_version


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
    expected_hashes: dict[str, str] = {}
    for line in sums_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        expected_hash, filename = line.split(None, 1)
        filename = filename.strip()
        if Path(filename).name != filename:
            raise AssertionError(f"Invalid artifact filename in SHA256SUMS.txt: {filename!r}")
        if filename in expected_hashes:
            raise AssertionError(f"Duplicate entry in SHA256SUMS.txt: {filename}")
        expected_hashes[filename] = expected_hash
    if not expected_hashes:
        raise AssertionError("SHA256SUMS.txt must contain at least one artifact checksum")
    actual_files = {
        item.name
        for item in dist_dir.iterdir()
        if item.is_file() and item.name != "SHA256SUMS.txt"
    }
    if set(expected_hashes) != actual_files:
        missing = sorted(actual_files - set(expected_hashes))
        extra = sorted(set(expected_hashes) - actual_files)
        raise AssertionError(
            "SHA256SUMS.txt does not exactly cover dist artifacts: "
            f"unlisted={missing}, missing={extra}"
        )
    for filename, expected_hash in expected_hashes.items():
        target = dist_dir / filename
        if not target.is_file():
            raise FileNotFoundError(f"Missing artifact referenced in SHA256SUMS.txt: {target}")
        actual_hash = _sha256(target)
        if actual_hash != expected_hash:
            raise AssertionError(
                f"Checksum mismatch for {filename}: expected {expected_hash}, got {actual_hash}"
            )
    print(f"Verified SHA256SUMS.txt in {dist_dir}")


class _JsonRpcLineReader:
    def __init__(self, proc: subprocess.Popen[str]) -> None:
        assert proc.stdout is not None
        self._proc = proc
        self._lines: queue.Queue[str | None] = queue.Queue()

        def _pump() -> None:
            try:
                for line in proc.stdout:  # type: ignore[union-attr]
                    self._lines.put(line)
            finally:
                self._lines.put(None)

        threading.Thread(target=_pump, daemon=True).start()

    def next_line(self, timeout: float) -> tuple[bool, str | None]:
        try:
            return True, self._lines.get(timeout=max(0.01, timeout))
        except queue.Empty:
            return False, None


def _read_jsonrpc_id(
    proc: subprocess.Popen[str],
    target_id: int,
    timeout: float = 15.0,
    reader: _JsonRpcLineReader | None = None,
) -> dict[str, object]:
    line_reader = reader or _JsonRpcLineReader(proc)
    deadline = time.monotonic() + max(0.01, float(timeout))
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise AssertionError(f"Timed out after {timeout:.1f}s waiting for id={target_id}")
        received, line = line_reader.next_line(remaining)
        if not received:
            raise AssertionError(f"Timed out after {timeout:.1f}s waiting for id={target_id}")
        if line is None:
            stderr = ""
            if proc.stderr is not None and proc.poll() is not None:
                with contextlib.suppress(OSError, ValueError):
                    stderr = proc.stderr.read()
            raise AssertionError(f"Unexpected EOF waiting for id={target_id}; stderr={stderr!r}")
        line = line.strip()
        if not line:
            continue
        payload = json.loads(line)
        if isinstance(payload, dict) and payload.get("id") == target_id:
            return payload


def _verify_discovery_text(text: str) -> None:
    """Check all public guidance using the policy from the source being built."""
    policy = ROOT / "src" / "cityu_tronclass_mcp" / "tool_policy.py"
    withheld = runpy.run_path(str(policy))["WITHHELD_TOOLS"]
    assert all(
        not re.search(rf"(?<![a-zA-Z0-9_])_?{re.escape(name)}(?![a-zA-Z0-9_])", text)
        for name in withheld
    ), "A withheld tool is present in discovery or usage guidance"
    assert not re.search(r"rooms\s+book(?![a-zA-Z0-9_])|confirmation_token", text), "Obsolete booking instructions"


def _verify_public_registry(tools: list[dict[str, object]]) -> None:
    """Check the installed registry by name, including omissions and duplicates."""
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    _verify_discovery_text(readme)
    section = readme.partition('<a id="tools"></a>')[2].partition('<a id="guides"></a>')[0]
    documented = re.findall(r"^\|\s*`([a-z][a-z0-9_]*)`\s*\|", section, re.MULTILINE)
    expected = set(documented)
    assert len(documented) == len(expected) == 62, "Expected 62 distinct documented tools"
    assert isinstance(tools, list)
    _verify_discovery_text(json.dumps(tools, ensure_ascii=False))
    names = [str(tool["name"]) for tool in tools]
    actual = set(names)
    assert len(names) == len(actual), "Duplicate names in tools/list"
    assert actual == expected, (
        f"Installed MCP registry mismatch: missing={sorted(expected - actual)}, "
        f"unexpected={sorted(actual - expected)}"
    )


def _verify_stdio_mcp_handshake(cli_exe: Path, env: dict[str, str]) -> None:
    proc = subprocess.Popen(
        [str(cli_exe), "serve", "--transport", "stdio"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        env=env,
    )
    try:
        assert proc.stdin is not None
        reader = _JsonRpcLineReader(proc)
        proc.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "build-release-verify", "version": "1.0"},
                    },
                }
            )
            + "\n"
        )
        proc.stdin.flush()
        init_resp = _read_jsonrpc_id(proc, 1, timeout=15.0, reader=reader)
        assert "result" in init_resp, f"Invalid initialize response: {init_resp!r}"
        _verify_discovery_text(json.dumps(init_resp["result"], ensure_ascii=False))

        proc.stdin.write(
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
            + "\n"
            + json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            + "\n"
        )
        proc.stdin.flush()
        list_resp = _read_jsonrpc_id(proc, 2, timeout=15.0, reader=reader)
        result_obj = list_resp.get("result")
        assert isinstance(result_obj, dict), f"Missing tools/list result: {list_resp!r}"
        tools = result_obj.get("tools", [])
        _verify_public_registry(tools)

        proc.stdin.close()
        proc.stdin = None
        rc = proc.wait(timeout=15)
        assert rc == 0, f"MCP stdio process exited with {rc}"
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            if stream is not None:
                stream.close()


def _verify_single_artifact_install(artifact_path: Path, *, run_handshake: bool) -> None:
    with tempfile.TemporaryDirectory(prefix="cityu-pkg-verify-") as tmp:
        tmp_path = Path(tmp)
        venv_dir = tmp_path / "venv"
        mcp_home = tmp_path / "mcp_home"
        mcp_home.mkdir(parents=True, exist_ok=True)

        venv.EnvBuilder(with_pip=True).create(venv_dir)
        bin_dir = venv_dir / ("Scripts" if sys.platform == "win32" else "bin")
        py_exe = bin_dir / ("python.exe" if sys.platform == "win32" else "python")
        cli_exe = bin_dir / ("cityu-tronclass-mcp.exe" if sys.platform == "win32" else "cityu-tronclass-mcp")
        alias_exe = bin_dir / ("cityu-mcp.exe" if sys.platform == "win32" else "cityu-mcp")

        subprocess.run([str(py_exe), "-m", "pip", "install", "--quiet", str(artifact_path)], check=True)

        env = os.environ.copy()
        env["CITYU_TRONCLASS_MCP_HOME"] = str(mcp_home)
        env["CITYU_TRONCLASS_MCP_DISABLE_KEYRING"] = "1"
        env["PYTHONUTF8"] = "1"
        verify_offline = None
        if env.get("CITYU_CI_OFFLINE") == "1":
            # Only runtime checks are offline. Build and pip have already run.
            guard = runpy.run_path(str(ROOT / "scripts" / "ci_offline.py"))
            verify_offline = guard["prepare"](tmp_path, env)

        v1 = subprocess.run(
            [str(cli_exe), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            env=env,
        )
        v2 = subprocess.run(
            [str(alias_exe), "--version"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            env=env,
        )
        status_proc = subprocess.run(
            [str(cli_exe), "status"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            env=env,
        )
        doc_proc = subprocess.run(
            [str(cli_exe), "doctor"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            env=env,
        )
        skill_proc = subprocess.run(
            [str(cli_exe), "skill", "export"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
            env=env,
        )

        status_json = json.loads(status_proc.stdout)
        doc_json = json.loads(doc_proc.stdout)
        assert status_json["ok"] is True
        assert doc_json["ok"] is True
        assert "name: cityu-tronclass" in skill_proc.stdout
        _verify_discovery_text(skill_proc.stdout)
        expected_skill = (ROOT / "skills" / "cityu-tronclass" / "SKILL.md").read_text(encoding="utf-8")
        assert skill_proc.stdout.strip() == expected_skill.strip(), "Installed Skill differs from source"
        assert v1.stdout.strip()
        assert v2.stdout.strip()
        if run_handshake:
            _verify_stdio_mcp_handshake(cli_exe, env)
        if verify_offline is not None:
            verify_offline(5 + int(run_handshake))
        print(f"Verified isolated install: {v1.stdout.strip()} ({artifact_path.name})")


def verify_isolated_wheel_install(dist_dir: Path) -> None:
    wheels = sorted(dist_dir.glob("*.whl"))
    sdists = sorted(dist_dir.glob("*.tar.gz"))
    if not wheels:
        raise FileNotFoundError(f"No .whl found in {dist_dir}")
    if not sdists:
        raise FileNotFoundError(f"No .tar.gz sdist found in {dist_dir}")
    # Regression fixtures stay in the source archive, never in the package
    # installed by a client. Include the files required to run the tests there.
    with zipfile.ZipFile(wheels[0]) as archive:
        assert not any(
            {"tests", "retained"}.intersection(name.split("/")) for name in archive.namelist()
        ), "Test fixtures must not be installed with the MCP package"
    required = {
        "scripts/build_release.py", "scripts/ci_offline.py", "uv.lock", "Dockerfile", "docker-compose.yml",
        ".github/workflows/ci.yml", ".github/workflows/release.yml",
        "tests/retained/__init__.py", "tests/retained/clients.py", "tests/retained/adapters.py",
        "tests/retained/fixtures.py", "tests/retained/rooms_cli.py.txt",
    }
    with tarfile.open(sdists[0], "r:gz") as archive:
        paths = {entry.name.partition("/")[2] for entry in archive if entry.isfile()}
    assert not required - paths, f"Source archive missing regression files: {sorted(required - paths)}"
    _verify_single_artifact_install(wheels[0], run_handshake=True)
    _verify_single_artifact_install(sdists[0], run_handshake=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build and verify CityU-Tronclass-MCP release artifacts.")
    parser.add_argument("--dist-dir", default=str(ROOT / "dist"))
    parser.add_argument("--verify-version", action="store_true")
    parser.add_argument("--expected-tag", default="")
    parser.add_argument("--verify-checksums", action="store_true")
    parser.add_argument("--verify-install", action="store_true")
    parser.add_argument("--version-only", action="store_true")
    args = parser.parse_args(argv)

    if args.verify_version or args.expected_tag or args.version_only:
        verify_version_consistency(args.expected_tag)
    if args.version_only:
        return 0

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

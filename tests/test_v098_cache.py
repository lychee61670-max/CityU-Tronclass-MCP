"""Regression coverage for shared download directories and isolated material caches."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
import pytest

from cityu_tronclass_mcp import calendar_public, config, materials
from cityu_tronclass_mcp.download_links import DownloadLinkBroker
from cityu_tronclass_mcp.errors import AppError
from cityu_tronclass_mcp.http_client import TronClassHttpClient
from cityu_tronclass_mcp.tronclass import TronClassClient
from cityu_tronclass_mcp.vault import SessionRecord, SessionVault, StoredCookie


def _broker(paths: config.AppPaths) -> DownloadLinkBroker:
    vault = SessionVault(paths)
    vault.save(
        SessionRecord(
            auth_method="browser_sso",
            cookies=[StoredCookie(name="session", value="test", domain=config.TRONCLASS_HOST)],
        )
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/courses/50/activities":
            upload = {"id": 202, "name": "notes.txt", "allow_download": True}
            return httpx.Response(200, json={"activities": [{"id": 1, "uploads": [upload]}]})
        if request.url.path == "/api/uploads/202/blob":
            return httpx.Response(200, content=b"notes")
        return httpx.Response(404)

    client = TronClassHttpClient(vault, rpm=6000, transport=httpx.MockTransport(handler))
    return DownloadLinkBroker(
        vault,
        http_client=client,
        tronclass=TronClassClient(client),
        cache_dir=paths.cache_dir,
        public_base_url="https://mcp.example.com",
    )


def _stale(path: Path) -> Path:
    path.write_bytes(b"in progress")
    old = time.time() - 3600
    os.utime(path, (old, old))
    return path


def test_busy_other_process_does_not_break_one_time_ticket_close_or_read_file() -> None:
    paths = config.resolve_paths()
    broker = _broker(paths)
    materials_dir = paths.materials_cache_dir
    broker.cache_dir.mkdir(parents=True, exist_ok=True)
    materials_dir.mkdir(parents=True, exist_ok=True)
    agent = _stale(broker.cache_dir / ".agent_101_busy.part")
    part = _stale(materials_dir / ".upload_101_busy.download")
    meta = materials_dir / "upload_101.meta.json"
    meta.write_text('{"cached_at": 0}', encoding="utf-8")
    cached = _stale(materials_dir / "upload_101.txt")
    orphan = _stale(materials_dir / "upload_303.txt")
    unrelated = _stale(broker.cache_dir / ".agent_404_old.part")

    script = """
import sys
from pathlib import Path
from cityu_tronclass_mcp.materials import upload_lock
agent, materials = map(Path, sys.argv[1:])
with upload_lock(agent, 101), upload_lock(materials, 101), upload_lock(materials, 303):
    print("ready", flush=True)
    sys.stdin.readline()
"""
    env = dict(os.environ, PYTHONPATH=str(Path(materials.__file__).resolve().parents[1]))
    with subprocess.Popen(
        [sys.executable, "-c", script, str(broker.cache_dir), str(materials_dir)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=env,
        text=True,
    ) as child:
        try:
            assert child.stdout.readline().strip() == "ready"
            ticket = broker.issue(upload_id=202, course_id=50, filename="notes.txt")
            token = ticket["download_url"].rsplit("/", 1)[-1]
            prepared = broker.consume_and_prepare(token)
            assert prepared.path.read_bytes() == b"notes"
            prepared.path.unlink()
            with pytest.raises(AppError) as exc:
                broker.consume(token)
            assert exc.value.code == "download_ticket_invalid"
            broker.close()
            assert not unrelated.exists()
            result = materials.download_and_read_upload(
                broker.vault, 202, course_id=50, http_client=broker.http_client
            )
            assert result["text"] == "notes"
            assert all(path.exists() for path in (agent, part, cached, meta, orphan))
        finally:
            child.communicate(input="\n", timeout=10)
    assert child.returncode == 0
    broker.close()
    assert not agent.exists()
    assert materials.purge_expired_material_cache(materials_dir, 3600) == 4


def test_fresh_files_are_skipped_before_acquiring_locks() -> None:
    broker = _broker(config.resolve_paths())
    target = broker.vault.paths.materials_cache_dir
    target.mkdir(parents=True, exist_ok=True)
    broker.cache_dir.mkdir(parents=True, exist_ok=True)
    (target / "upload_7.meta.json").write_text(json.dumps({"cached_at": time.time()}), encoding="utf-8")
    (target / "upload_7.txt").touch()
    (target / ".upload_8_fresh.download").touch()
    (broker.cache_dir / ".agent_9_fresh.part").touch()
    assert materials.purge_expired_material_cache(target, 3600) == 0
    broker.close()
    assert not list(target.glob(".upload_*.lock"))
    assert not list(broker.cache_dir.glob(".upload_*.lock"))


def test_cleanup_rechecks_stale_candidates_after_lock(tmp_path, monkeypatch) -> None:
    part = _stale(tmp_path / ".upload_9_old.download")
    meta = tmp_path / "upload_10.meta.json"
    meta.write_text('{"cached_at": 0}', encoding="utf-8")
    cached = _stale(tmp_path / "upload_10.txt")
    pending = _stale(tmp_path / "upload_11.txt")
    real_lock = materials._cross_process_lock

    @contextmanager
    def refresh_while_locking(path, **kwargs):
        with real_lock(path, **kwargs):
            if path.name == ".upload_9.lock":
                part.touch()
            if path.name == ".upload_10.lock":
                meta.write_text(json.dumps({"cached_at": time.time()}), encoding="utf-8")
            if path.name == ".upload_11.lock":
                (tmp_path / "upload_11.meta.json").write_text(
                    json.dumps({"cached_at": time.time()}), encoding="utf-8"
                )
            yield

    monkeypatch.setattr(materials, "_cross_process_lock", refresh_while_locking)
    assert materials.purge_expired_material_cache(tmp_path, 60) == 0
    assert all(path.exists() for path in (part, cached, meta, pending))


def test_deeply_nested_damaged_metadata_cannot_abort_cleanup(tmp_path) -> None:
    damaged = tmp_path / "upload_101.meta.json"
    damaged.write_text("[" * 20_000, encoding="utf-8")
    assert materials.purge_expired_material_cache(tmp_path, 3600) == 1
    assert not damaged.exists()


def test_opportunistic_cleanup_does_not_weaken_foreground_lock(tmp_path, monkeypatch) -> None:
    attempts = []

    def busy(path, timeout=5.0):
        attempts.append(timeout)
        raise AppError("vault_locked", "busy")

    monkeypatch.setattr(materials, "_cross_process_lock", busy)
    stale = _stale(tmp_path / ".upload_3_busy.download")
    assert materials.purge_expired_material_cache(tmp_path, 60) == 0
    assert stale.exists()
    assert not materials._get_upload_lock(tmp_path, 3).locked()
    with pytest.raises(AppError, match="busy"), materials.upload_lock(tmp_path, 3):
        pytest.fail("Foreground access must be blocked.")
    assert attempts == [0, 5.0]


def test_custom_vault_materials_cache_is_cleared_and_override_takes_precedence(tmp_path) -> None:
    paths = config.AppPaths(data_dir=tmp_path / "data", cache_dir=tmp_path / "cache")
    broker = _broker(paths)
    args = {"course_id": 50, "http_client": broker.http_client}
    assert materials.download_and_read_upload(broker.vault, 202, **args)["text"] == "notes"
    assert (paths.materials_cache_dir / "upload_202.txt").read_bytes() == b"notes"
    assert not (config.resolve_paths().materials_cache_dir / "upload_202.txt").exists()
    explicit = tmp_path / "explicit"
    result = materials.download_and_read_upload(broker.vault, 202, cache_dir=explicit, **args)
    assert not result["from_cache"]
    broker.vault.clear(clear_cache=True)
    assert not paths.materials_cache_dir.exists()
    assert (explicit / "upload_202.txt").read_bytes() == b"notes"


@pytest.mark.parametrize("cache", ["materials", "calendars"])
def test_expired_stream_part_cleanup_preserves_recent_and_unrelated_files(tmp_path, cache) -> None:
    stale = _stale(tmp_path / ".dl_old.part")
    fresh = tmp_path / ".dl_live.part"
    fresh.touch()
    unrelated = _stale(tmp_path / "other.part")
    if cache == "materials":
        assert materials.purge_expired_material_cache(tmp_path, 86400) == 1
    else:
        calendar_public._purge_expired_calendar_cache(tmp_path, 86400)
    assert not stale.exists()
    assert fresh.exists()
    assert unrelated.exists()


def test_cache_clear_unlinks_symlinks_without_counting_or_deleting_external_files(tmp_path) -> None:
    paths = config.resolve_paths()
    paths.cache_dir.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    external = outside / "private.txt"
    external.write_bytes(b"private")
    links = (paths.materials_cache_dir, paths.calendar_cache_dir, paths.cache_dir / "agent_downloads")
    try:
        for link in links:
            link.symlink_to(outside, target_is_directory=True)
    except OSError as exc:
        pytest.skip(f"Directory symlinks unavailable: {exc}")
    counts = materials.clear_all_caches(paths)
    assert counts == {"materials_removed": 0, "calendars_removed": 0, "agent_downloads_removed": 0}
    assert external.read_bytes() == b"private"
    assert all(not link.is_symlink() for link in links)


def test_cache_clear_only_counts_successful_removals(monkeypatch) -> None:
    paths = config.resolve_paths()
    paths.materials_cache_dir.mkdir()
    kept = paths.materials_cache_dir / "kept"
    removed = paths.materials_cache_dir / "removed"
    kept.touch()
    removed.touch()
    monkeypatch.setattr(materials.shutil, "rmtree", lambda *args, **kwargs: removed.unlink())
    assert materials.clear_all_caches(paths)["materials_removed"] == 1
    assert kept.exists()

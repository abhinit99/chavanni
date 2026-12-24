"""Files are readable only by the user running the app, under a normal umask (issue #31)."""

from __future__ import annotations

import logging
import os
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from chavanni.cli.main import main as cli_main
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.db.restore import database_access_lock, restore_database
from chavanni.core.jobs import backup_database, run_job
from chavanni.core.seed_demo import seed_demo_data
from chavanni.web.app import create_app
from chavanni.web.auth import create_session, session_cookie_name
from tests.support.permissions import assert_private


def _assert_private_tree(root: Path) -> None:
    """Every directory under (and including) `root` is 0700 and every file 0600."""
    assert_private(root)
    for dirpath, dirnames, filenames in os.walk(root):
        for name in [*dirnames, *filenames]:
            p = Path(dirpath) / name
            if p.is_symlink():
                continue
            assert_private(p)


def _cfg(tmp_path: Path) -> Config:
    return Config.load(data_dir=tmp_path / "data", config_dir=tmp_path / "cfg")


@pytest.mark.skipif(os.name == "nt", reason="Windows uses inheritable ACLs, not a Unix umask")
def test_umask_in_these_tests_is_a_normal_one() -> None:
    old = os.umask(0o022)
    try:
        assert old == 0o022
    finally:
        os.umask(old)


def test_ensure_dirs_creates_private_folders(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    for d in (cfg.data_dir, cfg.config_dir, cfg.imports_dir, cfg.backups_dir, cfg.locks_dir):
        assert_private(d)


def test_ensure_dirs_fixes_existing_loose_files_and_folders(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    # What an older version left behind: 0755 folders and 0644 files, including WAL files,
    # raw statements, backups and lock files.
    files = [
        cfg.db_path,
        cfg.db_path.with_name("chavanni.db-wal"),
        cfg.db_path.with_name("chavanni.db-shm"),
        cfg.imports_dir / ("a" * 64),
        cfg.backups_dir / "daily" / "chavanni-2026-01-01.db",
        cfg.backups_dir / "monthly" / "chavanni-2026-01.db",
        cfg.backups_dir / "pre-migration" / "chavanni-v1-to-v2-x.db",
        cfg.backups_dir / "pre-migration" / "chavanni-v1-to-v2-x.db.fingerprint",
        cfg.backups_dir / "pre-restore" / "x-unverified" / "chavanni.db",
        cfg.locks_dir / "database.lock",
        cfg.locks_dir / "backup.lock",
        cfg.config_dir / "config.toml",
    ]
    for f in files:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
        f.chmod(0o644)
    for d in {f.parent for f in files} | {cfg.data_dir, cfg.config_dir}:
        d.chmod(0o755)

    cfg.ensure_dirs()

    _assert_private_tree(cfg.data_dir)
    _assert_private_tree(cfg.config_dir)


def test_failure_to_fix_permissions_is_a_warning_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    stuck = cfg.imports_dir / ("b" * 64)
    stuck.write_bytes(b"x")
    stuck.chmod(0o644)
    from chavanni.core import permissions

    real_tighten = permissions._tighten

    def flaky_tighten(path: Path) -> None:
        if path == stuck:
            raise PermissionError(1, "Operation not permitted")
        real_tighten(path)

    monkeypatch.setattr(permissions, "_tighten", flaky_tighten)
    with caplog.at_level(logging.WARNING):
        cfg.ensure_dirs()  # must not raise
    assert any(str(stuck) in r.getMessage() for r in caplog.records)
    # Everything else was still tightened.
    assert_private(cfg.imports_dir)


def test_new_database_and_wal_files_are_private(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    assert_private(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    try:
        seed_demo_data(conn)  # a write leaves a -wal and -shm beside the database
        wal = cfg.db_path.with_name("chavanni.db-wal")
        shm = cfg.db_path.with_name("chavanni.db-shm")
        assert wal.exists() and shm.exists()
        assert_private(wal)
        assert_private(shm)
    finally:
        conn.close()


def test_migrate_alone_creates_a_private_database(tmp_path: Path) -> None:
    db = tmp_path / "fresh" / "chavanni.db"
    migrate(db)
    assert_private(db)
    assert_private(db.parent)


def test_migrate_tightens_an_existing_loose_database(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    cfg.db_path.chmod(0o644)
    migrate(cfg.db_path)  # already current: still fixes the mode
    assert_private(cfg.db_path)


def test_pre_migration_backup_is_private(tmp_path: Path, next_migration) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    next_migration.make_older_db(cfg.db_path)
    migrate(cfg.db_path, backups_dir=cfg.backups_dir)
    pre = cfg.backups_dir / "pre-migration"
    assert list(pre.glob("*.db"))
    _assert_private_tree(cfg.backups_dir)
    assert_private(cfg.db_path)


def test_scheduled_backups_and_lock_files_are_private(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    res = run_job(cfg, "backup")
    assert res.status == "ok"
    assert list((cfg.backups_dir / "daily").glob("*.db"))
    assert list((cfg.backups_dir / "monthly").glob("*.db"))
    assert list(cfg.locks_dir.glob("*.lock"))
    _assert_private_tree(cfg.backups_dir)
    _assert_private_tree(cfg.locks_dir)


def test_database_lock_file_is_private(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    with database_access_lock(cfg):
        assert_private(cfg.locks_dir / "database.lock")
        assert_private(cfg.locks_dir)


def test_restore_leaves_private_files(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    try:
        seed_demo_data(conn)
        kept = tmp_path / "kept.db"
        shutil.copy(Path(str(backup_database(conn, cfg)["backup_path"])), kept)
    finally:
        conn.close()
    kept.chmod(0o644)  # a backup the user copied somewhere keeps whatever mode it has

    restore_database(cfg, kept)

    assert_private(cfg.db_path)
    assert list((cfg.backups_dir / "pre-restore").glob("*.db"))
    _assert_private_tree(cfg.data_dir)


def test_restore_over_a_damaged_database_leaves_private_files(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    try:
        seed_demo_data(conn)
        kept = tmp_path / "kept.db"
        shutil.copy(Path(str(backup_database(conn, cfg)["backup_path"])), kept)
    finally:
        conn.close()
    cfg.db_path.write_bytes(b"not a database" * 100)
    cfg.db_path.chmod(0o644)

    restore_database(cfg, kept)

    assert_private(cfg.db_path)
    _assert_private_tree(cfg.data_dir)


def test_raw_statement_saved_by_a_web_import_is_private(tmp_path: Path) -> None:
    cfg = _cfg(tmp_path)
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    conn = connect_rw(cfg.db_path)
    try:
        seed_demo_data(conn)
        sess = create_session(conn, scope="full")
    finally:
        conn.close()
    client = TestClient(create_app(cfg), base_url="https://localhost")
    client.cookies.set(session_cookie_name(cfg), sess.session_id)
    hdrs = {"Origin": "https://localhost"}
    csv = (
        b"symbol,isin,trade_date,exchange,trade_type,quantity,price,trade_id\n"
        b"TCS,INE467B01029,2026-10-05,NSE,buy,5,4100.00,Z99\n"
    )
    prev = client.post("/api/imports/preview", files={"file": ("z.csv", csv, "text/csv")}, headers=hdrs)
    assert prev.status_code == 200, prev.text
    data = prev.json()
    acc_key = data["unconfirmed_accounts"][0]["account_key"]
    done = client.post(
        "/api/imports/commit",
        json={"preview_token": data["preview_token"], "pan_confirmations": {acc_key: "ABCDE1234F"}},
        headers=hdrs,
    )
    assert done.status_code == 200, done.text
    saved = list(cfg.imports_dir.iterdir())
    assert len(saved) == 1
    assert_private(saved[0])
    assert_private(cfg.imports_dir)


def test_cli_sets_a_private_umask_for_every_command(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(tmp_path / "cfg"))
    os.umask(0o022)
    cli_main(["migrate"])
    if os.name != "nt":
        assert os.umask(0o022) == 0o077
    _assert_private_tree(tmp_path / "data")


def test_cli_import_leaves_a_private_raw_statement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(tmp_path / "cfg"))
    cli_main(["migrate"])
    cli_main(["seed-demo"])
    csv = tmp_path / "z.csv"
    csv.write_bytes(
        b"symbol,isin,trade_date,exchange,trade_type,quantity,price,trade_id\n"
        b"TCS,INE467B01029,2026-10-05,NSE,buy,5,4100.00,Z99\n"
    )
    os.umask(0o022)  # as if something reset it
    cli_main(["import", str(csv), "--commit", "--pan", "ABCDE1234F"])
    saved = list((tmp_path / "data" / "imports").iterdir())
    assert len(saved) == 1
    assert_private(saved[0])
    _assert_private_tree(tmp_path / "data")

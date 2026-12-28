#!/usr/bin/env python3
"""Check a Windows ZIP the way a person would use it, without touching a real ledger.

Usage: python scripts/check_windows_package.py dist/windows/Chavanni-<version>-windows-x64.zip

It reads the ZIP, extracts it into a made-up folder whose name has spaces and non-ASCII letters,
moves the application folder, and then runs only the bundled interpreter with Windows' own folders
on PATH and every Chavanni folder set to a throwaway one. It checks that the runtime, the bundled
frontend, an Excel file and a WASM plugin work, that the server starts, serves the frontend and
stops, and that the tray launcher starts, backs up, restarts and quits. Run it on Windows x64.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DRIVER_SOURCE = ROOT / "tests" / "platform" / "TrayDriver.cs"
STATIC = "python/Lib/site-packages/chavanni/web/static"
NO_WINDOW = 0x08000000
FORBIDDEN = re.compile(r"__pycache__|\.py[co]$|/python/Scripts/|\.venv|chavanni\.db|master\.key|node_modules")
REQUIRED = (
    "Chavanni.exe",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "python/python.exe",
    "python/python312._pth",
    f"{STATIC}/index.html",
    f"{STATIC}/.vite/manifest.json",
    f"{STATIC}/THIRD_PARTY_NOTICES.md",
)

RUNTIME = """
import json, sys, sqlite3
from pathlib import Path
from zoneinfo import ZoneInfo
import win32job
from chavanni import __version__
from chavanni.cli.start import check_frontend_built
from chavanni.core.install_kind import install_kind, stdio_mcp_argv
from chavanni.core.ledger.fmv_2018 import listed_fmv_2018
ZoneInfo("Asia/Kolkata")
print(json.dumps({
    "version": __version__, "python": sys.version_info[:2], "sqlite": sqlite3.sqlite_version,
    "kind": install_kind(), "fmv_rows": len(listed_fmv_2018()), "index": str(check_frontend_built()),
    "mcp": stdio_mcp_argv(), "prefix": sys.prefix,
}))
"""

WORKERS = """
import io
import openpyxl
from chavanni.core.extensions.plugins import BUNDLED_DIR
from chavanni.core.extensions.wasm_runner import run_wasm_plugin
from chavanni.core.ingest.parsers.mapped_columns import load_table

book = openpyxl.Workbook()
book.active.append(["Trade date", "Symbol", "Quantity", "Price"])
book.active.append(["2026-06-15", "EXAMPLE", 10, 123])
data = io.BytesIO()
book.save(data)
table = str(load_table(data.getvalue(), "synthetic.xlsx"))
assert "Quantity" in table and "EXAMPLE" in table, table[:300]

result = run_wasm_plugin(
    plugin_id="asset_drift",
    wasm_bytes=(BUNDLED_DIR / "asset_drift" / "plugin.wasm").read_bytes(),
    input_payload={"schema_version": 1, "run_date": "2026-06-15", "settings": {}, "views": {}},
)
assert {"schema_version", "cards"} <= set(result.output), sorted(result.output)
print("ok")
"""

PREPARE = """
from contextlib import closing
from chavanni.cli.start import _store_started_version
from chavanni.core.config import Config
from chavanni.core.db.connect import connect_rw
from chavanni.core.db.migrate import migrate
from chavanni.core.installation import installation_id
from chavanni.core.scheduler import SCHEDULED_JOBS, update_job_schedule

cfg = Config.load()
cfg.ensure_dirs()
migrate(cfg.db_path)
with closing(connect_rw(cfg.db_path)) as db:
    for job in SCHEDULED_JOBS:
        update_job_schedule(db, job.job_name, enabled=False, cron=job.default_cron)
    _store_started_version(db, "0.4.0")
print(installation_id(cfg))
"""

READ_ID = "from chavanni.core.config import Config; from chavanni.core.installation import installation_id; print(installation_id(Config.load()))"


def step(message: str) -> None:
    print(f"ok  {message}", flush=True)


def check_archive(archive: Path) -> str:
    sidecar = archive.with_name(archive.name + ".sha256").read_text("ascii").strip()
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    assert sidecar == f"{digest}  {archive.name}", f"Checksum file does not match: {sidecar}"
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None, "A file in the ZIP is damaged."
        names = z.namelist()
        top = {name.split("/")[0] for name in names}
        assert len(top) == 1, f"The ZIP must hold one folder, not {sorted(top)[:5]}"
        folder = top.pop()
        assert len({n.lower() for n in names}) == len(names), "Two names differ only by case."
        assert max(map(len, names)) < 200, "A path is too long for Windows' default limit."
        bad = [n for n in names if FORBIDDEN.search(n)]
        assert not bad, f"Files that must not ship: {bad[:5]}"
        missing = [r for r in REQUIRED if f"{folder}/{r}" not in names]
        assert not missing, f"Missing from the ZIP: {missing}"
        # The package must not remember the machine that built it.
        mine = {str(ROOT).lower(), ROOT.as_posix().lower()}
        for name in names:
            if name.endswith(("/RECORD", "/direct_url.json", ".pth", "._pth")) and any(
                m in z.read(name).decode("utf-8", "ignore").lower() for m in mine
            ):
                raise AssertionError(f"{name} names the build folder.")
    step(f"ZIP {archive.name}: checksum, CRCs, names and contents")
    return folder


def run(command: list[object], env: dict[str, str], cwd: Path, timeout: float) -> str:
    done = subprocess.run(
        [str(c) for c in command], env=env, cwd=cwd, capture_output=True, timeout=timeout,
        text=True, encoding="utf-8", creationflags=NO_WINDOW,
    )
    assert done.returncode == 0, f"{str(command[-1])[:80]!r} failed ({done.returncode}): {done.stderr[-700:]}"
    return done.stdout.strip()


def request(port: int, path: str) -> tuple[int, dict[str, str], bytes]:
    # The server accepts only its own name, which Windows' resolver may not know. Connect directly.
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        conn.request("GET", path, headers={"Host": f"chavanni.localhost:{port}"})
        response = conn.getresponse()
        return response.status, dict(response.getheaders()), response.read()
    finally:
        conn.close()


def check_server(python: list[object], env: dict[str, str], profile: Path, static: Path) -> None:
    process = subprocess.Popen(
        [str(c) for c in python] + ["-m", "chavanni", "start", "--desktop-pipe", "--no-browser",
                                    "--log-file", str(profile / "server.log")],
        env=env, cwd=profile, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL, creationflags=NO_WINDOW,
    )
    try:
        ready = None
        for _ in range(20):
            event = json.loads(process.stdout.readline())
            if event["event"] == "ready":
                ready = event
                break
            assert event["event"] == "starting", event
        assert ready, "The server never reported that it was ready."
        status, headers, body = request(ready["port"], "/")
        assert status == 200 and body == (static / "index.html").read_bytes()
        assert any(k.lower() == "content-security-policy" for k in headers), "No CSP header."
        assets = sorted(set(re.findall(rb'(?:src|href)="(/assets/[^"]+)"', body)))
        assert assets, "index.html names no assets."
        for asset in assets:
            status, _, served = request(ready["port"], asset.decode())
            assert status == 200 and served == (static / asset.decode()[1:]).read_bytes(), asset
        assert request(ready["port"], "/api/health")[0] == 200
    finally:
        process.stdin.close()
        try:
            code = process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            raise
    assert code == 0, f"The server stopped with exit code {code}."
    assert not (profile / "data" / "locks" / "web.runtime.json").exists()
    step(f"server: production frontend ({len(assets)} assets), health, stop on request")


def tree(root: Path) -> set[Path]:
    return {p.relative_to(root) for p in root.rglob("*")}


def check_tray(python: list[object], env: dict[str, str], profile: Path, app: Path, current: str) -> None:
    data, config = Path(env["CHAVANNI_DATA_DIR"]), Path(env["CHAVANNI_CONFIG_DIR"])
    identity = run(python + ["-c", PREPARE], env, profile, 90)
    assert len(identity) == 32, identity
    compiler = Path(env["SYSTEMROOT"]) / "Microsoft.NET" / "Framework64" / "v4.0.30319" / "csc.exe"
    driver = app / "TrayDriver.exe"
    run([compiler, "/nologo", "/platform:x64", f"/out:{driver}", DRIVER_SOURCE], env, profile, 60)
    before = tree(app)
    out = run([driver, "ready", "backup", "restart", "ready", "quit"], env, profile, 150)
    assert tree(app) == before, "Running the launcher changed the program folder."
    assert (config / "installation_id").read_text().strip() == identity
    assert not (data / "locks" / "web.runtime.json").exists(), "A runtime record was left behind."
    assert not list((data / "locks").glob("signin-*.html")), "A sign-in handoff was left behind."
    assert (data / "logs" / "desktop.log").is_file()
    pre = list((data / "backups" / "pre-upgrade").glob("*.db"))
    daily = list((data / "backups" / "daily").glob("*.db"))
    assert len(pre) == len(daily) == 1, (pre, daily)
    for path, version in ((pre[0], "0.4.0"), (daily[0], current), (data / "chavanni.db", current)):
        db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True)
        try:
            assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",), path
            row = db.execute("SELECT value FROM app_settings WHERE key='_last_started_version'").fetchone()
            assert row == (version,), (path, row)
        finally:
            db.close()
    step(f"tray launcher: {' -> '.join(line.split(':')[0] for line in out.splitlines())}; both backups intact")


def main() -> int:
    if os.name != "nt" or sys.maxsize <= 2**32:
        print("Run this on Windows x64.", file=sys.stderr)
        return 2
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    archive = Path(sys.argv[1]).resolve()
    folder = check_archive(archive)

    work = Path(tempfile.mkdtemp(prefix="Chavanni check \u092e "))
    try:
        profile = work / "profile \u091a"
        scratch = profile / "tmp"
        scratch.mkdir(parents=True)
        with zipfile.ZipFile(archive) as z:
            z.extractall(work)
        app = (work / folder).rename(work / "moved \u0928 Chavanni")
        system = os.environ["SYSTEMROOT"]
        env = {k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR", "COMSPEC")}
        env.update(
            PATH=system + "\\System32",
            CHAVANNI_DATA_DIR=str(profile / "test data"),
            CHAVANNI_CONFIG_DIR=str(profile / "test config"),
            CHAVANNI_NO_UPDATE_CHECK="1",
            HOME=str(profile), USERPROFILE=str(profile), LOCALAPPDATA=str(profile / "Local"),
            TEMP=str(scratch), TMP=str(scratch),
        )
        python = [app / "python" / "python.exe", "-I", "-B", "-X", "utf8"]
        static = app / "python" / "Lib" / "site-packages" / "chavanni" / "web" / "static"

        info = json.loads(run(python + ["-c", RUNTIME], env, profile, 60))
        assert info["python"] == [3, 12] and info["kind"] == "app", info
        assert info["fmv_rows"] > 3000, info
        assert Path(info["prefix"]).resolve().is_relative_to(app.resolve()), info
        assert Path(info["index"]).resolve().is_relative_to(app.resolve()), info
        assert str(app.resolve()).lower() in " ".join(info["mcp"]).lower(), info["mcp"]
        step(f"runtime: Chavanni {info['version']}, Python 3.12, SQLite {info['sqlite']}, valuation table")

        assert run(python + ["-c", WORKERS], env, profile, 120) == "ok"
        step("workers: Excel import and the bundled WASM plugin")

        check_server(python, env, profile, static)
        check_tray(python, env, profile, app, info["version"])
        before = run(python + ["-c", READ_ID], env, profile, 60)
        app.rename(work / "moved again")
        after = run([work / "moved again" / "python" / "python.exe", "-I", "-B", "-X", "utf8", "-c", READ_ID], env, profile, 60)
        assert before == after, "The installation ID changed when the folder moved."
        step("moving the program folder keeps the installation ID")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    assert not work.exists(), f"Could not remove {work}"
    print("Windows package check passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

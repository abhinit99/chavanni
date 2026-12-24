"""Run the Windows tray menu against the real CLI and a throwaway ledger."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from chavanni.core.config import Config
from chavanni.core.db.migrate import migrate
from chavanni.web.runtime_state import read_runtime_record
from tests.support.permissions import assert_private
from tests.web.test_chavanni_start import _disable_scheduled_jobs

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows Forms launcher")


@pytest.fixture(scope="module")
def tray_build(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tmp_path = tmp_path_factory.mktemp("winforms")
    root = tmp_path / "launcher"
    project = Path(__file__).resolve().parents[2] / "desktop" / "windows" / "Chavanni.csproj"
    subprocess.run(
        [
            "dotnet",
            "msbuild",
            str(project),
            "-nologo",
            "-verbosity:quiet",
            "-warnAsError",
            f"-p:OutputPath={root}\\",
            f"-p:BaseIntermediateOutputPath={tmp_path / 'obj'}\\",
        ],
        cwd=tmp_path,
        env=dict(
            os.environ,
            DOTNET_CLI_HOME=str(tmp_path),
            DOTNET_GENERATE_ASPNET_CERTIFICATE="false",
            DOTNET_CLI_TELEMETRY_OPTOUT="1",
        ),
        check=True,
        timeout=90,
    )
    compiler = Path(os.environ["SystemRoot"]) / r"Microsoft.NET\Framework64\v4.0.30319\csc.exe"
    subprocess.run(
        [
            compiler,
            "/nologo",
            "/platform:x64",
            f"/out:{root / 'TrayDriver.exe'}",
            Path(__file__).with_name("TrayDriver.cs"),
        ],
        check=True,
        timeout=30,
    )
    return root


@pytest.fixture
def launcher(tray_build: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Config]:
    root = shutil.copytree(tray_build, tmp_path / "Chavanni ऐप")

    # Run the actual interpreter (not a venv redirector) with the test environment's
    # dependencies and an entry point that substitutes the SPA and browser only.
    python = root / "python"
    python.mkdir()
    base = Path(sys._base_executable).parent
    for binary in [base / "python.exe", *base.glob("*.dll")]:
        shutil.copy2(binary, python)
    (python / "python._pth").write_text(
        "\n".join([".", *(p for p in sys.path if p and Path(p).is_absolute())]), encoding="utf-8"
    )
    (root / "index.html").write_text("<html></html>", encoding="utf-8")
    (python / "chavanni.py").write_text(
        """\
import os, sys
from pathlib import Path
sys.path.pop(0)
from chavanni.cli import main, start
start.spa.STATIC_DIR = Path.cwd()
start.has_gui_session = lambda: True
def record_browser(path):
    with Path('browser').open('a') as opened:
        print('opened', file=opened)
    return True
start.open_in_browser = record_browser
with Path('calls').open('a', encoding='utf-8') as f:
    print(os.getpid(), *sys.argv[1:], file=f)
main.main()
""",
        encoding="utf-8",
    )
    cfg = Config.load(data_dir=tmp_path / "नया data", config_dir=tmp_path / "config")
    cfg.ensure_dirs()
    migrate(cfg.db_path)
    _disable_scheduled_jobs(cfg)
    monkeypatch.setenv("CHAVANNI_DATA_DIR", str(cfg.data_dir))
    monkeypatch.setenv("CHAVANNI_CONFIG_DIR", str(cfg.config_dir))
    monkeypatch.setenv("CHAVANNI_NO_UPDATE_CHECK", "1")
    return root / "TrayDriver.exe", cfg


def test_tray_quiet_start_backup_restart_open_and_quit(launcher: tuple[Path, Config]) -> None:
    driver, cfg = launcher
    subprocess.run(
        [driver, "ready", "backup", "restart", "ready", "open", "ready", "quit"],
        timeout=60,
        check=True,
    )
    calls = (driver.parent / "calls").read_text(encoding="utf-8").splitlines()
    assert len([line for line in calls if "start --desktop-pipe --log-file" in line]) == 2
    assert sum("--no-browser" in line for line in calls) == 2
    assert sum("--reopen-only" in line for line in calls) == 1
    assert (driver.parent / "browser").read_text().splitlines() == ["opened"]
    assert list((cfg.backups_dir / "daily").glob("*.db"))
    log = cfg.data_dir / "logs" / "desktop.log"
    assert_private(log)
    assert log.read_text(encoding="utf-8").count("Application shutdown complete") == 2
    assert not list(cfg.locks_dir.glob("signin-*.html"))
    assert read_runtime_record(cfg) is None


def test_tray_cannot_restart_or_quit_an_external_server(launcher: tuple[Path, Config]) -> None:
    driver, cfg = launcher
    with subprocess.Popen(
        [
            driver.parent / "python" / "python.exe",
            "-I", "-B", "-X", "utf8", "-m", "chavanni", "start", "--desktop-pipe", "--no-browser",
        ],
        cwd=driver.parent,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as server:
        try:
            deadline = time.monotonic() + 20
            while True:
                record = read_runtime_record(cfg)
                if record is not None and record.status == "ready":
                    break
                assert server.poll() is None and time.monotonic() < deadline
                time.sleep(0.1)
            result = subprocess.run(
                [driver, "ready", "quit"], capture_output=True, timeout=30, check=True
            )
            assert b"ready: restart=False" in result.stdout
            record = read_runtime_record(cfg)
            assert record is not None and record.pid == server.pid
            assert server.poll() is None
            assert not (driver.parent / "browser").exists()
            assert not list(cfg.locks_dir.glob("signin-*.html"))
        finally:
            try:
                server.communicate(timeout=15)
            except subprocess.TimeoutExpired:
                server.kill()
                raise
    assert server.returncode == 0


def test_quit_while_resolving_paths_never_launches_server(launcher: tuple[Path, Config]) -> None:
    driver, cfg = launcher
    subprocess.run([driver, "quit"], timeout=30, check=True)
    calls = (driver.parent / "calls").read_text(encoding="utf-8")
    assert "desktop-helper paths" in calls and "--desktop-pipe" not in calls
    assert read_runtime_record(cfg) is None

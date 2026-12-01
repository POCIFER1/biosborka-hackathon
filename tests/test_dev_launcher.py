import importlib.util
import os
from pathlib import Path
import socket
import subprocess
import sys

import pytest

spec = importlib.util.spec_from_file_location(
    "patentflow_dev", Path(__file__).resolve().parents[1] / "scripts/dev.py",
)
dev = importlib.util.module_from_spec(spec)
spec.loader.exec_module(dev)


def test_initialize_creates_consistent_credentials_without_overwriting(tmp_path):
    path = tmp_path / ".env"
    dev.initialize(path)
    values = dev.read_environment(path)
    assert values["CHIMRAR_API_TOKEN"].isascii()
    assert len(values["CHIMRAR_API_TOKEN"]) >= 32
    assert values["POSTGRES_PASSWORD"] in values["CHIMRAR_DATABASE_URL"]
    original = path.read_bytes()
    with pytest.raises(dev.StartupError, match="уже существует"):
        dev.initialize(path)
    assert path.read_bytes() == original
    if os.name != "nt":
        assert path.stat().st_mode & 0o777 == 0o600


def test_environment_values_are_data_and_quotes_preserve_special_characters(tmp_path):
    path = tmp_path / ".env"
    path.write_text(
        "# Configuration\n"
        "export TOKEN='space # dollar$ and = equals'\n"
        'LITERAL="$(touch unexpected)"\n'
        "INLINE=hello # comment\n"
        "HASH=word#fragment\n"
        "EMPTY=\n", encoding="utf-8")
    assert dev.read_environment(path) == {
        "TOKEN": "space # dollar$ and = equals",
        "LITERAL": "$(touch unexpected)",
        "INLINE": "hello", "HASH": "word#fragment", "EMPTY": "",
    }
    assert not (tmp_path / "unexpected").exists()


@pytest.mark.parametrize("line", ["invalid line", "9KEY=bad", "KEY='unclosed", "KEY=two words"])
def test_malformed_configuration_has_a_readable_error(tmp_path, line):
    path = tmp_path / ".env"
    path.write_text(line, encoding="utf-8")
    with pytest.raises(dev.StartupError):
        dev.read_environment(path)


def test_one_environment_configures_api_worker_and_proxy(tmp_path, monkeypatch):
    for key in ("CHIMRAR_DATABASE_URL", "CHIMRAR_API_TOKEN", "CHIMRAR_API_PORT",
                "CHIMRAR_FRONTEND_PORT", "CHIMRAR_STORAGE_ROOT", "CHIMRAR_API_URL"):
        monkeypatch.delenv(key, raising=False)
    path = tmp_path / ".env"
    path.write_text("CHIMRAR_DATABASE_URL=postgresql://user:password@localhost/db\n"
                    "CHIMRAR_API_TOKEN=local-token\n"
                    "CHIMRAR_API_PORT=18000\nCHIMRAR_FRONTEND_PORT=15173\n"
                    "CHIMRAR_STORAGE_ROOT=.chimrar/test-originals\n", encoding="utf-8")
    env, api_port, frontend_port = dev.prepare_environment(path)
    assert (api_port, frontend_port) == (18000, 15173)
    assert env["CHIMRAR_API_URL"] == "http://127.0.0.1:18000"
    assert env["CHIMRAR_API_TOKEN"] == "local-token"
    assert env["CHIMRAR_DATABASE_URL"].startswith("postgresql+psycopg://")
    assert Path(env["CHIMRAR_STORAGE_ROOT"]).is_absolute()
    monkeypatch.setenv("CHIMRAR_API_PORT", "18001")
    assert dev.prepare_environment(path)[1] == 18001


@pytest.mark.parametrize("value", ["not-a-port", "0", "65536"])
def test_invalid_ports_are_rejected(value):
    with pytest.raises(dev.StartupError):
        dev.port_value({"PORT": value}, "PORT", 8000)


def test_occupied_port_is_reported():
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        with pytest.raises(dev.StartupError, match=str(port)):
            dev.require_free_port(port)


def test_startup_error_identifies_failed_child(tmp_path):
    process = subprocess.Popen([sys.executable, "-c", "raise SystemExit(2)"])
    process.wait()
    with pytest.raises(dev.StartupError, match="Worker"):
        dev.wait_ready([("Worker", process, tmp_path / "worker.log")],
                       "http://127.0.0.1:1", timeout=1)


@pytest.mark.skipif(os.name == "nt", reason="POSIX process-group shutdown")
def test_shutdown_reaps_processes_started_by_launcher(tmp_path):
    processes = [
        ("API", subprocess.Popen(
            [sys.executable, "-c", "import time\ntime.sleep(30)"],
            start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
         tmp_path / "api.log"),
        ("Worker", subprocess.Popen(
            [sys.executable, "-c", "import time\ntime.sleep(30)"],
            start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL),
         tmp_path / "worker.log"),
    ]
    dev.stop_processes(processes)
    assert all(process.poll() is not None for _, process, _ in processes)


def test_compose_uses_the_selected_env_file(tmp_path, monkeypatch):
    from types import SimpleNamespace
    calls = []
    monkeypatch.setattr(dev.shutil, "which", lambda name: "/tools/docker")
    def run(command, **kwargs):
        calls.append((command, kwargs))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(dev.subprocess, "run", run)
    monkeypatch.setattr(dev, "database_available", lambda url: True)
    env = {"CHIMRAR_DATABASE_URL": "postgresql+psycopg://user:password@127.0.0.1:55432/db"}
    path = tmp_path / "development.env"
    dev.compose_database(env, path)
    assert calls[1][0] == ["/tools/docker", "compose", "--env-file", str(path),
                           "up", "-d", "postgres"]
    assert calls[1][1]["env"] == env


def test_compose_requires_a_local_configured_database(tmp_path):
    with pytest.raises(dev.StartupError, match="CHIMRAR_DATABASE_URL"):
        dev.compose_database({"CHIMRAR_DATABASE_URL": "postgresql+psycopg://user@db.example/db"},
                             tmp_path / ".env")


def test_invalid_database_url_is_reported_without_echoing_credentials(tmp_path, monkeypatch):
    monkeypatch.delenv("CHIMRAR_DATABASE_URL", raising=False)
    monkeypatch.delenv("CHIMRAR_API_TOKEN", raising=False)
    path = tmp_path / ".env"
    path.write_text("CHIMRAR_DATABASE_URL='invalid-secret-url'\nCHIMRAR_API_TOKEN=token\n",
                    encoding="utf-8")
    with pytest.raises(dev.StartupError) as error:
        dev.prepare_environment(path)
    assert "CHIMRAR_DATABASE_URL" in str(error.value)
    assert "invalid-secret-url" not in str(error.value)

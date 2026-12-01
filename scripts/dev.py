"""Start the local PatentFlow API, worker and Vite using one configuration."""
import argparse
import importlib.util
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import time
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]


class StartupError(Exception):
    pass


def read_environment(path):
    if not path.is_file():
        raise StartupError(f"Файл {path} отсутствует. Создайте конфигурацию командой --init.")
    values = {}
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, separator, raw = line.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise StartupError(f"Некорректная строка {number} в {path.name}.")
        try:
            tokens = shlex.split(raw, comments=False)
        except ValueError:
            raise StartupError(f"Проверьте кавычки в строке {number} файла {path.name}.") from None
        if len(tokens) > 1 and not tokens[1].startswith("#"):
            raise StartupError(f"Заключите значение с пробелами в кавычки, строка {number}.")
        values[key] = tokens[0] if tokens else ""
    return values


def initialize(path):
    password = secrets.token_urlsafe(24)
    values = {
        "POSTGRES_DB": "chimrar",
        "POSTGRES_USER": "chimrar",
        "POSTGRES_PASSWORD": password,
        "CHIMRAR_DATABASE_URL": f"postgresql+psycopg://chimrar:{quote(password, safe='')}@127.0.0.1:55432/chimrar",
        "CHIMRAR_API_TOKEN": secrets.token_urlsafe(32),
        "CHIMRAR_STORAGE_ROOT": ".chimrar/originals",
        "CHIMRAR_MAX_FILE_BYTES": "20971520",
        "CHIMRAR_API_PORT": "8000",
        "CHIMRAR_FRONTEND_PORT": "5173",
        "CHIMRAR_OLLAMA_MODEL": "",
        "CHIMRAR_OLLAMA_EMBED_MODEL": "",
        "CHIMRAR_OLLAMA_PORT": "11434",
    }
    text = "\n".join(f"{key}={shlex.quote(value)}" for key, value in values.items()) + "\n"
    try:
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise StartupError(f"{path} уже существует. Проверьте текущие настройки.") from None
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        file.write(text)
    print(f"Создан {path}. Пароль БД и токен API сгенерированы.", flush=True)


def port_value(env, key, default):
    try:
        port = int(env.get(key, str(default)))
        if not 1 <= port <= 65535:
            raise ValueError
        return port
    except ValueError:
        raise StartupError(f"{key} должен быть целым числом от 1 до 65535.") from None


def require_free_port(port):
    with socket.socket() as listener:
        try:
            listener.bind(("127.0.0.1", port))
        except OSError:
            raise StartupError(f"Порт {port} занят или недоступен. Проверьте процессы и настройки портов.") from None


def check_dependencies():
    if not (3, 12) <= sys.version_info[:2] < (3, 14):
        raise StartupError("Запустите скрипт в окружении Python 3.12 или 3.13.")
    missing = [name for name in ("fastapi", "sqlalchemy", "psycopg", "alembic", "rdkit", "docx")
               if importlib.util.find_spec(name) is None]
    if missing:
        raise StartupError("Установите зависимости в этом окружении командой python -m pip install -e '.[test]'.")
    node = shutil.which("node")
    if node is None:
        raise StartupError("Установите Node.js, затем выполните npm ci --prefix frontend.")
    result = subprocess.run([node, "--version"], capture_output=True, text=True, check=True)
    match = re.match(r"v(\d+)\.(\d+)", result.stdout)
    if match is None:
        raise StartupError("Не удалось определить версию Node.js.")
    major, minor = map(int, match.groups())
    if not (major == 20 and minor >= 19 or major == 22 and minor >= 12 or major > 22):
        raise StartupError("Vite требует Node.js 20.19+ ветки 20 или Node.js 22.12+.")
    vite = ROOT / "frontend/node_modules/vite/bin/vite.js"
    if not vite.is_file():
        raise StartupError("Установите frontend-зависимости командой npm ci --prefix frontend.")
    return node, vite


def database_available(url):
    from sqlalchemy import create_engine
    engine = None
    try:
        engine = create_engine(url, connect_args={"connect_timeout": 2})
        with engine.connect() as connection:
            connection.exec_driver_sql("SELECT 1")
        return True
    except Exception:
        return False
    finally:
        if engine is not None:
            engine.dispose()


def compose_database(env, path):
    from sqlalchemy.engine import make_url
    url = make_url(env["CHIMRAR_DATABASE_URL"])
    if url.host not in {"127.0.0.1", "localhost"} or url.port != 55432:
        raise StartupError("PostgreSQL недоступен. Запустите БД, указанную в CHIMRAR_DATABASE_URL.")
    docker = shutil.which("docker")
    if docker is None:
        raise StartupError("PostgreSQL недоступен. Установите и запустите Docker либо настройте доступную PostgreSQL в .env.")
    result = subprocess.run([docker, "compose", "version"], capture_output=True)
    if result.returncode:
        raise StartupError("Проверьте установку Docker Compose.")
    print("Запуск PostgreSQL из compose.yaml…", flush=True)
    subprocess.run([docker, "compose", "--env-file", str(path), "up", "-d", "postgres"],
                   cwd=ROOT, env=env, check=True, timeout=180)
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        if database_available(env["CHIMRAR_DATABASE_URL"]):
            return
        time.sleep(1)
    raise StartupError("PostgreSQL не стал доступен за 60 секунд. Проверьте docker compose logs postgres.")


def prepare_environment(path):
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import ArgumentError
    env = {**read_environment(path), **os.environ}
    token = env.get("CHIMRAR_API_TOKEN", "")
    if not token.strip() or not token.isascii():
        raise StartupError("Укажите непустой ASCII-токен CHIMRAR_API_TOKEN в .env.")
    try:
        url = make_url(env["CHIMRAR_DATABASE_URL"])
    except (KeyError, ValueError, ArgumentError):
        raise StartupError("Проверьте CHIMRAR_DATABASE_URL в .env.") from None
    if url.get_backend_name() != "postgresql":
        raise StartupError("CHIMRAR_DATABASE_URL должен указывать на PostgreSQL.")
    if url.drivername == "postgresql":
        env["CHIMRAR_DATABASE_URL"] = url.set(drivername="postgresql+psycopg").render_as_string(hide_password=False)
    api_port = port_value(env, "CHIMRAR_API_PORT", 8000)
    frontend_port = port_value(env, "CHIMRAR_FRONTEND_PORT", 5173)
    if api_port == frontend_port:
        raise StartupError("API и frontend должны использовать разные порты.")
    env["CHIMRAR_API_URL"] = f"http://127.0.0.1:{api_port}"
    storage = Path(env.get("CHIMRAR_STORAGE_ROOT", ".chimrar/originals")).expanduser()
    if not storage.is_absolute():
        storage = ROOT / storage
    env["CHIMRAR_STORAGE_ROOT"] = str(storage)
    return env, api_port, frontend_port


def wait_ready(processes, url, timeout=30):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for name, process, log in processes:
            if process.poll() is not None:
                raise StartupError(f"{name} завершился. Проверьте {log}.")
        try:
            with urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except (URLError, TimeoutError, OSError):
            pass
        time.sleep(0.25)
    raise StartupError(f"Сервис не стал доступен за {timeout} секунд. Проверьте логи.")


def stop_processes(processes):
    for _, process, _ in reversed(processes):
        if process.poll() is None:
            if os.name == "nt":
                process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                try:
                    os.killpg(process.pid, signal.SIGINT)
                except ProcessLookupError:
                    pass
    deadline = time.monotonic() + 8
    for _, process, _ in reversed(processes):
        try:
            process.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                process.kill()
            else:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
            process.wait()


def run_services(env, node, vite, api_port, frontend_port):
    processes = []
    log_dir = ROOT / ".chimrar/logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    commands = [
        ("API", [sys.executable, "-m", "uvicorn", "backend.app.api:app_factory", "--factory",
                 "--host", "127.0.0.1", "--port", str(api_port)], ROOT),
        ("Worker", [sys.executable, "-m", "backend.app.worker"], ROOT),
        ("Frontend", [node, str(vite), "--host", "127.0.0.1", "--port",
                      str(frontend_port), "--strictPort"], ROOT / "frontend"),
    ]
    try:
        for name, command, cwd in commands:
            path = log_dir / f"{name.lower()}.log"
            with path.open("w", encoding="utf-8") as log:
                process = subprocess.Popen(
                    command, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT,
                    start_new_session=os.name != "nt",
                    creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0,
                )
            processes.append((name, process, path))
        wait_ready(processes, f"http://127.0.0.1:{api_port}/openapi.json")
        wait_ready(processes, f"http://127.0.0.1:{frontend_port}/")
        print(f"PatentFlow запущен — http://127.0.0.1:{frontend_port}", flush=True)
        print(f"API — http://127.0.0.1:{api_port}/docs", flush=True)
        print(f"Логи — {log_dir}. Для завершения нажмите Ctrl+C.", flush=True)
        while True:
            for name, process, log in processes:
                if process.poll() is not None:
                    raise StartupError(f"{name} завершился. Проверьте {log}.")
            time.sleep(0.5)
    finally:
        stop_processes(processes)
        if processes:
            print("API, worker и frontend остановлены.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=ROOT / ".env")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--init", action="store_true", help="Создать локальный .env")
    mode.add_argument("--check", action="store_true", help="Проверить настройки и доступность БД")
    parser.add_argument("--no-db-start", action="store_true", help="Использовать уже запущенную БД")
    args = parser.parse_args()
    path = args.env_file.expanduser().resolve()
    try:
        if args.init:
            initialize(path)
            return 0
        node, vite = check_dependencies()
        env, api_port, frontend_port = prepare_environment(path)
        if args.check:
            if not database_available(env["CHIMRAR_DATABASE_URL"]):
                raise StartupError("PostgreSQL недоступен. Проверьте БД и CHIMRAR_DATABASE_URL.")
            print("Настройки, зависимости и подключение к PostgreSQL проверены.", flush=True)
            print("Модель перевода указана. Проверьте запуск Ollama и наличие модели." if env.get("CHIMRAR_OLLAMA_MODEL")
                  else "Для перевода русских исходников укажите CHIMRAR_OLLAMA_MODEL.", flush=True)
            return 0
        require_free_port(api_port)
        require_free_port(frontend_port)
        if not database_available(env["CHIMRAR_DATABASE_URL"]):
            if args.no_db_start:
                raise StartupError("PostgreSQL недоступен. Запустите настроенную БД.")
            compose_database(env, path)
        print("Применение миграций…", flush=True)
        subprocess.run([sys.executable, "-m", "alembic", "upgrade", "head"],
                       cwd=ROOT, env=env, check=True)
        run_services(env, node, vite, api_port, frontend_port)
        return 0
    except KeyboardInterrupt:
        return 0
    except (StartupError, OSError, subprocess.SubprocessError) as error:
        print(f"Ошибка запуска — {error}", file=sys.stderr)
        return 1


def shutdown_requested(signum, frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, shutdown_requested)
    raise SystemExit(main())

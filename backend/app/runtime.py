import os
from pathlib import Path

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from backend.app.storage import LocalStorage


def runtime():
    engine = create_engine(os.environ["CHIMRAR_DATABASE_URL"], pool_pre_ping=True)
    storage = LocalStorage(
        Path(os.getenv("CHIMRAR_STORAGE_ROOT", ".chimrar/originals")),
        int(os.getenv("CHIMRAR_MAX_FILE_BYTES", str(20 * 1024 * 1024))),
    )
    return sessionmaker(engine, expire_on_commit=False), storage

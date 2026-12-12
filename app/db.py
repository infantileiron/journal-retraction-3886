import sqlite3
from contextlib import contextmanager
from pathlib import Path

from app.errors import Unavailable
from app.schema import SCHEMA, VERSION

# 增量迁移：键为“从该旧版本升级”所需执行的建表语句。
MIGRATIONS = {
    1: [
        """CREATE TABLE IF NOT EXISTS proof_batches (
    batch_id TEXT PRIMARY KEY,
    version INTEGER NOT NULL,
    proof_digest TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)""",
        """CREATE TABLE IF NOT EXISTS proof_slips (
    batch_id TEXT NOT NULL REFERENCES proof_batches(batch_id),
    doi TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    registered INTEGER NOT NULL CHECK(registered IN (0,1)),
    volume_arrived INTEGER NOT NULL CHECK(volume_arrived IN (0,1)),
    version INTEGER NOT NULL,
    PRIMARY KEY (batch_id, doi, version)
)""",
        """CREATE TABLE IF NOT EXISTS proof_sheets (
    sheet_id TEXT PRIMARY KEY,
    batch_id TEXT NOT NULL REFERENCES proof_batches(batch_id),
    version INTEGER NOT NULL,
    proof_digest TEXT NOT NULL,
    print_opinion TEXT NOT NULL CHECK(print_opinion IN ('本期付印','等卷合印')),
    verified_count INTEGER NOT NULL,
    pending_dois TEXT NOT NULL,
    returned_dois TEXT NOT NULL,
    total INTEGER NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)""",
        """CREATE TABLE IF NOT EXISTS print_runs (
    run_no INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    sheet_id TEXT NOT NULL,
    proof_digest TEXT NOT NULL,
    print_opinion TEXT NOT NULL,
    actor TEXT NOT NULL,
    created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
)""",
        """CREATE TABLE IF NOT EXISTS print_requests (
    actor TEXT NOT NULL,
    key TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    run_no INTEGER NOT NULL REFERENCES print_runs(run_no),
    PRIMARY KEY (actor, key)
)""",
    ],
}


class Store:
    def __init__(self, path):
        self.path = Path(path)

    def connect(self):
        db = sqlite3.connect(self.path, isolation_level=None, timeout=4)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=4000")
        return db

    def initialize(self):
        self.path.parent.mkdir(exist_ok=True, parents=True)
        with self.transaction(write=True, prepare=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version > VERSION:
                raise Unavailable("Database was written by a newer version")
            if version != VERSION:
                if version == 0:
                    for statement in SCHEMA.split(";"):
                        if statement.strip():
                            db.execute(statement)
                while version < VERSION:
                    for statement in MIGRATIONS.get(version, ()):
                        db.execute(statement)
                    version += 1
                db.execute(f"PRAGMA user_version={VERSION}")

    @contextmanager
    def transaction(self, write=False, prepare=False):
        try:
            db = self.connect()
        except sqlite3.Error as error:
            raise Unavailable("Database cannot be opened") from error
        try:
            if prepare:
                db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db
            db.commit()
        except sqlite3.OperationalError as error:
            db.rollback()
            raise Unavailable("Database is busy or unavailable") from error
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def check(self):
        with self.transaction() as db:
            db.execute("SELECT 1 FROM live").fetchone()
            return db.execute("PRAGMA journal_mode").fetchone()[0]

import sqlite3

from app import database


class FakeCursor:
    def fetchone(self):
        return {"value": 1}


class FakeConnection:
    def __init__(self):
        self.executed = []

    def execute(self, query, params=None):
        self.executed.append((query, params))
        return FakeCursor()


class FakeConnectionContext:
    def __init__(self, connection):
        self.connection = connection
        self.entered = False
        self.exited = False

    def __enter__(self):
        self.entered = True
        return self.connection

    def __exit__(self, exc_type, exc_value, traceback):
        self.exited = True
        return False


class FakePool:
    def __init__(self, context):
        self.context = context
        self.timeout = None

    def connection(self, timeout):
        self.timeout = timeout
        return self.context


def test_postgres_connection_uses_pool_context_and_releases_connection(monkeypatch):
    connection = FakeConnection()
    context = FakeConnectionContext(connection)
    pool = FakePool(context)
    monkeypatch.setattr(database, "DATABASE_URL", "postgresql://test")
    monkeypatch.setattr(database, "_postgres_pool", pool)

    with database.get_connection() as conn:
        assert conn.is_postgresql
        conn.execute("SELECT ?", (7,))
        assert conn.execute("SELECT 1").fetchone() == {"value": 1}

    assert pool.timeout == 15
    assert context.entered
    assert context.exited
    assert connection.executed[0] == ("SELECT %s", (7,))


def test_sqlite_connection_behavior_is_preserved(monkeypatch, tmp_path):
    database_path = tmp_path / "research-os.db"
    monkeypatch.setattr(database, "DATABASE_URL", f"sqlite:///{database_path}")
    monkeypatch.setattr(database, "APP_ENV", "development")

    with database.get_connection() as conn:
        conn.execute("CREATE TABLE sample (id INTEGER PRIMARY KEY)")
        conn.execute("INSERT INTO sample (id) VALUES (?)", (1,))
        row = conn.execute("SELECT id FROM sample").fetchone()

    assert row["id"] == 1
    assert database_path.exists()

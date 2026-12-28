import os
import sqlite3
import threading
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.config import APP_ENV, DATABASE_URL, PRODUCTION_ENVS

DATABASE_ERRORS = (sqlite3.Error, psycopg.Error)

_postgres_pool = None
_postgres_pool_lock = threading.Lock()


class PostgresConnection:
    is_postgresql = True

    def __init__(self, connection_context):
        self._connection_context = connection_context
        # Preserve direct-connection use; pooled contexts are entered by with.
        self._direct_connection = callable(getattr(connection_context, "execute", None))
        self.connection = connection_context if self._direct_connection else None

    def __enter__(self):
        if not self._direct_connection:
            self.connection = self._connection_context.__enter__()
        elif hasattr(self.connection, "__enter__"):
            self.connection.__enter__()
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        if self._direct_connection:
            if hasattr(self.connection, "__exit__"):
                return self.connection.__exit__(exc_type, exc_value, traceback)
            return False
        return self._connection_context.__exit__(exc_type, exc_value, traceback)

    def __getattr__(self, name):
        if self.connection is None:
            return getattr(self._connection_context, name)
        return getattr(self.connection, name)

    def execute(self, query, params=None):
        return self.connection.execute(query.replace("?", "%s"), params)


def _get_postgres_pool():
    global _postgres_pool
    if _postgres_pool is None:
        with _postgres_pool_lock:
            if _postgres_pool is None:
                try:
                    max_size = max(2, min(10, int(os.getenv("DB_POOL_MAX_SIZE", "5"))))
                except ValueError:
                    max_size = 5
                _postgres_pool = ConnectionPool(
                    conninfo=DATABASE_URL,
                    min_size=1,
                    max_size=max_size,
                    timeout=15,
                    max_lifetime=1800,
                    max_idle=300,
                    kwargs={
                        "row_factory": dict_row,
                        "connect_timeout": 10,
                        "keepalives": 1,
                        "keepalives_idle": 30,
                        "keepalives_interval": 10,
                        "keepalives_count": 3,
                    },
                    open=False,
                    name="research-os-postgres",
                )
                # ConnectionPool reconnects in the background after transient
                # database outages; requests wait only up to the pool timeout.
                _postgres_pool.open(wait=False)
    return _postgres_pool


def get_connection():
    if DATABASE_URL.startswith("postgresql://"):
        return PostgresConnection(_get_postgres_pool().connection(timeout=15))

    if not DATABASE_URL.startswith("sqlite:///") or APP_ENV in PRODUCTION_ENVS:
        raise RuntimeError("SQLite connections are disabled in production")

    db_path = Path(DATABASE_URL.replace("sqlite:///", "", 1))
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def verify_database_connection() -> None:
    required_schema = (
        "SELECT id, username, email, password_hash, api_token FROM users LIMIT 0",
        "SELECT id, user_id, query, results, workspace_id, created_at FROM searches LIMIT 0",
        "SELECT id, user_id, claim_text, status, workspace_id, created_at FROM claims LIMIT 0",
        "SELECT id, user_id, source_id, source_title, authors, year, doi, url, excerpt, evidence_type, relation, confidence, workspace_id, created_at FROM evidence LIMIT 0",
        "SELECT claim_id, evidence_id FROM claim_evidence LIMIT 0",
        "SELECT id, user_id, source_claim_id, target_claim_id, relation, workspace_id, created_at FROM claim_relations LIMIT 0",
        "SELECT id, user_id, title, research_question, notes, created_at, updated_at FROM research_workspaces LIMIT 0",
        "SELECT id, user_id, title, summary, summary_through_message_id, archived, created_at, updated_at FROM ai_chat_sessions LIMIT 0",
        "SELECT id, session_id, user_id, role, content, created_at FROM ai_chat_messages LIMIT 0",
        "SELECT id, display_name, role, description, instruction_version, enabled, max_attempts FROM agent_definitions LIMIT 0",
        "SELECT id, user_id, agent_id, task_type, objective, context_json, status, priority, attempt_count, max_attempts, budget_units, budget_units_used, idempotency_key, lease_owner, lease_expires_at, result_json, error_code, created_at, updated_at, completed_at FROM agent_tasks LIMIT 0",
        "SELECT id, task_id, user_id, event_type, from_status, to_status, metadata_json, created_at FROM agent_task_events LIMIT 0",
        "SELECT id, task_id, user_id, worker_id, attempt_number, workflow_version, status, error_code, created_at, updated_at, completed_at FROM agent_review_runs LIMIT 0",
        "SELECT id, review_run_id, task_id, user_id, sequence, agent_id, role, status, provider, model, input_sha256, output_text, metadata_json, created_at FROM agent_review_checkpoints LIMIT 0",
        "SELECT id, user_id, scope_type, scope_id, filename, mime_type, size_bytes, sha256, content, created_at FROM attachments LIMIT 0",
        "SELECT id, evidence_id, user_id, source_text_sha256, excerpt_sha256, status, match_type, match_start, match_end, verification_method, checked_at FROM evidence_quote_verifications LIMIT 0",
    )
    with get_connection() as conn:
        conn.execute("SELECT 1").fetchone()
        for query in required_schema:
            conn.execute(query).fetchall()


def insert_and_get_id(conn, query, params):
    if getattr(conn, "is_postgresql", False):
        query = f"{query.rstrip().rstrip(';')} RETURNING id"
        row = conn.execute(query, params).fetchone()
        if row is None:
            raise RuntimeError("INSERT did not return an id")
        return row["id"]
    return conn.execute(query, params).lastrowid


def is_integrity_error(error):
    return isinstance(error, (sqlite3.IntegrityError, psycopg.IntegrityError))


def init_db() -> None:
    if APP_ENV in PRODUCTION_ENVS:
        raise RuntimeError("Automatic database initialization is disabled in production")
    if not DATABASE_URL.startswith("sqlite:///"):
        raise RuntimeError("PostgreSQL schema changes must be applied explicitly")

    with get_connection() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                email TEXT UNIQUE NOT NULL,
                password_hash TEXT NOT NULL,
                api_token TEXT UNIQUE NOT NULL
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS searches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                query TEXT NOT NULL,
                results TEXT NOT NULL,
                workspace_id INTEGER REFERENCES research_workspaces(id),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS claims (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                claim_text TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'draft',
                workspace_id INTEGER REFERENCES research_workspaces(id),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS evidence (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                source_id TEXT,
                source_title TEXT NOT NULL,
                authors TEXT NOT NULL DEFAULT '[]',
                year INTEGER,
                doi TEXT,
                url TEXT,
                excerpt TEXT,
                source_page_start INTEGER,
                source_page_end INTEGER,
                source_section TEXT,
                source_paragraph INTEGER,
                source_locator TEXT,
                source_location_status TEXT NOT NULL DEFAULT 'missing',
                source_location_method TEXT,
                source_location_recorded_at TEXT,
                evidence_type TEXT NOT NULL,
                relation TEXT NOT NULL,
                confidence REAL,
                workspace_id INTEGER REFERENCES research_workspaces(id),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id)
            )
            """
        )
        evidence_columns = {row[1] for row in conn.execute("PRAGMA table_info(evidence)").fetchall()}
        evidence_additive_columns = {
            "source_page_start": "INTEGER",
            "source_page_end": "INTEGER",
            "source_section": "TEXT",
            "source_paragraph": "INTEGER",
            "source_locator": "TEXT",
            "source_location_status": "TEXT NOT NULL DEFAULT 'missing'",
            "source_location_method": "TEXT",
            "source_location_recorded_at": "TEXT",
        }
        for column, column_type in evidence_additive_columns.items():
            if column not in evidence_columns:
                conn.execute(f"ALTER TABLE evidence ADD COLUMN {column} {column_type}")

        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS evidence_quote_verifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                evidence_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                source_text_sha256 TEXT NOT NULL,
                excerpt_sha256 TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('matched_exact','matched_whitespace_normalized','not_found','ambiguous')),
                match_type TEXT NOT NULL,
                match_start INTEGER,
                match_end INTEGER,
                verification_method TEXT NOT NULL,
                checked_at TEXT NOT NULL,
                FOREIGN KEY(evidence_id) REFERENCES evidence(id) ON DELETE CASCADE,
                FOREIGN KEY(user_id) REFERENCES users(id) ON DELETE CASCADE
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_evidence_quote_verifications_owner ON evidence_quote_verifications(user_id, evidence_id, id)")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS claim_evidence (
                claim_id INTEGER NOT NULL,
                evidence_id INTEGER NOT NULL,
                PRIMARY KEY (claim_id, evidence_id),
                FOREIGN KEY(claim_id) REFERENCES claims(id),
                FOREIGN KEY(evidence_id) REFERENCES evidence(id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS claim_relations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                source_claim_id INTEGER NOT NULL,
                target_claim_id INTEGER NOT NULL,
                relation TEXT NOT NULL,
                workspace_id INTEGER REFERENCES research_workspaces(id),
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id),
                FOREIGN KEY(source_claim_id) REFERENCES claims(id),
                FOREIGN KEY(target_claim_id) REFERENCES claims(id)
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS research_workspaces (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                research_question TEXT NOT NULL,
                notes TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id)
            )
            """
        )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS ai_chat_sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL DEFAULT 'محادثة جديدة',
                summary TEXT NOT NULL DEFAULT '',
                summary_through_message_id INTEGER NOT NULL DEFAULT 0,
                archived BOOLEAN NOT NULL DEFAULT FALSE,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(user_id) REFERENCES users(id)
            )
        """)
        session_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(ai_chat_sessions)").fetchall()
        }
        if "archived" not in session_columns:
            conn.execute(
                "ALTER TABLE ai_chat_sessions ADD COLUMN archived BOOLEAN NOT NULL DEFAULT FALSE"
            )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS ai_chat_messages (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                session_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('user', 'assistant')),
                content TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY(session_id) REFERENCES ai_chat_sessions(id) ON DELETE CASCADE,
                FOREIGN KEY(user_id) REFERENCES users(id)
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_chat_sessions_user_updated ON ai_chat_sessions(user_id, updated_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_ai_chat_messages_session_id ON ai_chat_messages(session_id, id)")
        conn.execute("""
            CREATE TABLE IF NOT EXISTS agent_definitions (
                id TEXT PRIMARY KEY, display_name TEXT NOT NULL, role TEXT NOT NULL,
                description TEXT NOT NULL, instruction_version INTEGER NOT NULL DEFAULT 1,
                enabled BOOLEAN NOT NULL DEFAULT 1, max_attempts INTEGER NOT NULL DEFAULT 3,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS agent_tasks (
                id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id),
                agent_id TEXT NOT NULL REFERENCES agent_definitions(id), task_type TEXT NOT NULL,
                objective TEXT NOT NULL, context_json TEXT NOT NULL DEFAULT '{}',
                status TEXT NOT NULL CHECK (status IN ('queued','running','awaiting_review','succeeded','failed','cancelled','expired','rejected')),
                priority INTEGER NOT NULL DEFAULT 0, attempt_count INTEGER NOT NULL DEFAULT 0,
                max_attempts INTEGER NOT NULL DEFAULT 3, budget_units INTEGER NOT NULL DEFAULT 10,
                budget_units_used INTEGER NOT NULL DEFAULT 0,
                idempotency_key TEXT, lease_owner TEXT, lease_expires_at TIMESTAMP,
                result_json TEXT, error_code TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, completed_at TIMESTAMP,
                UNIQUE(user_id, idempotency_key)
            )
        """)
        agent_task_columns = {
            row[1] for row in conn.execute("PRAGMA table_info(agent_tasks)").fetchall()
        }
        if "budget_units_used" not in agent_task_columns:
            conn.execute(
                "ALTER TABLE agent_tasks ADD COLUMN budget_units_used INTEGER NOT NULL DEFAULT 0"
            )

        conn.execute("""
            CREATE TABLE IF NOT EXISTS agent_task_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
                user_id INTEGER REFERENCES users(id), event_type TEXT NOT NULL,
                from_status TEXT, to_status TEXT, metadata_json TEXT NOT NULL DEFAULT '{}',
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_tasks_queue ON agent_tasks(status, priority DESC, created_at)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_tasks_user_created ON agent_tasks(user_id, created_at DESC)")
        conn.execute("""CREATE TABLE IF NOT EXISTS agent_review_runs (
            id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            worker_id TEXT NOT NULL, attempt_number INTEGER NOT NULL, workflow_version TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('running','completed','failed','interrupted')),
            error_code TEXT, created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP, completed_at TIMESTAMP,
            UNIQUE(task_id, attempt_number))""")
        conn.execute("""CREATE TABLE IF NOT EXISTS agent_review_checkpoints (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            review_run_id TEXT NOT NULL REFERENCES agent_review_runs(id) ON DELETE CASCADE,
            task_id TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            sequence INTEGER NOT NULL CHECK(sequence BETWEEN 1 AND 10),
            agent_id TEXT NOT NULL, role TEXT NOT NULL,
            status TEXT NOT NULL CHECK(status IN ('completed','failed')),
            provider TEXT, model TEXT, input_sha256 TEXT NOT NULL, output_text TEXT NOT NULL,
            metadata_json TEXT NOT NULL DEFAULT '{}', created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            UNIQUE(review_run_id, sequence))""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_review_runs_task ON agent_review_runs(task_id, attempt_number)")
        conn.execute("""CREATE TABLE IF NOT EXISTS agent_review_decisions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            review_run_id TEXT NOT NULL REFERENCES agent_review_runs(id) ON DELETE CASCADE,
            task_id TEXT NOT NULL REFERENCES agent_tasks(id) ON DELETE CASCADE,
            user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            decision TEXT NOT NULL CHECK(decision IN ('approve','reject','request_revision')),
            rationale TEXT NOT NULL CHECK(length(rationale) BETWEEN 20 AND 4000),
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )""")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_review_decisions_run ON agent_review_decisions(review_run_id, id)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_review_checkpoints_run ON agent_review_checkpoints(review_run_id, sequence)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_agent_task_events_task ON agent_task_events(task_id, id)")

        for table in ("searches", "claims", "evidence", "claim_relations"):
            existing_columns = {
                row[1] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()
            }
            if "workspace_id" not in existing_columns:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN workspace_id INTEGER")

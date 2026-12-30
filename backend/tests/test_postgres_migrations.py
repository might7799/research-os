from contextlib import AbstractContextManager

import pytest

import app.postgres_migrations as migrations


class FakeConnection(AbstractContextManager):
    def __init__(self, *, existing_tables=(), existing_columns=None, elsewhere=()):
        self.existing_tables = set(existing_tables)
        self.existing_columns = existing_columns or {}
        self.elsewhere = list(elsewhere)
        self.created = []

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        return False

    def execute(self, query, params=None):
        normalized = " ".join(query.split())
        if normalized.startswith("SELECT pg_advisory_xact_lock("):
            return FakeCursor([])
        if "current_database()" in normalized:
            return FakeCursor([{"database_name": "research", "schema_name": "public"}])
        if "FROM information_schema.tables" in normalized and "table_schema <> current_schema()" in normalized:
            return FakeCursor(self.elsewhere)
        if "FROM information_schema.tables" in normalized:
            return FakeCursor([{"table_name": name} for name in sorted(self.existing_tables)])
        if "FROM information_schema.columns" in normalized:
            table_name = params[0]
            return FakeCursor(
                [{"column_name": name} for name in self.existing_columns.get(table_name, set())]
            )
        if normalized.startswith("CREATE TABLE") or normalized.startswith("CREATE INDEX") or normalized.startswith("ALTER TABLE"):
            self.created.append(normalized)
            return FakeCursor([])
        raise AssertionError(f"Unexpected SQL in migration test: {normalized}")


class FakeCursor:
    def __init__(self, rows):
        self.rows = rows

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows


def test_migration_creates_all_eighteen_missing_tables_without_altering_existing(monkeypatch):
    connection = FakeConnection()
    monkeypatch.setattr(migrations, "get_connection", lambda: connection)
    monkeypatch.setattr(migrations, "verify_database_connection", lambda: None)

    result = migrations.migrate_postgres_schema()

    assert len([statement for statement in connection.created if statement.startswith("CREATE TABLE")]) == 18
    assert result == {
        "database": "research",
        "schema": "public",
        "created_tables": [
            "users",
            "research_workspaces",
            "searches",
            "claims",
            "evidence",
            "claim_evidence",
            "claim_relations",
            "ai_chat_sessions",
            "ai_chat_messages",
            "agent_definitions",
            "agent_tasks",
            "agent_task_events",
            "agent_review_runs",
            "agent_review_checkpoints",
            "agent_review_decisions",
            "attachments",
            "quote_verification_audit",
            "evidence_relevance_reviews",
        ],
        "existing_tables": [],
    }
    assert "REFERENCES users(id)" in connection.created[1]
    assert "REFERENCES research_workspaces(id)" in connection.created[2]


def test_migration_adds_archived_column_to_legacy_sessions_table(monkeypatch):
    legacy_columns = set(migrations.REQUIRED_COLUMNS["ai_chat_sessions"])
    connection = FakeConnection(existing_tables={"users", "ai_chat_sessions"}, existing_columns={"users": migrations.REQUIRED_COLUMNS["users"], "ai_chat_sessions": legacy_columns})
    monkeypatch.setattr(migrations, "get_connection", lambda: connection)
    monkeypatch.setattr(migrations, "verify_database_connection", lambda: None)
    migrations.migrate_postgres_schema()
    assert any(statement.startswith("ALTER TABLE ai_chat_sessions ADD COLUMN IF NOT EXISTS archived") for statement in connection.created)


def test_migration_stops_before_ddl_when_existing_table_is_incomplete(monkeypatch):
    connection = FakeConnection(
        existing_tables={"users"},
        existing_columns={"users": {"id", "username"}},
    )
    monkeypatch.setattr(migrations, "get_connection", lambda: connection)
    monkeypatch.setattr(migrations, "verify_database_connection", lambda: None)

    with pytest.raises(RuntimeError, match="Existing table users is incomplete"):
        migrations.migrate_postgres_schema()

    assert connection.created == []


def test_migration_stops_if_application_tables_exist_in_another_schema(monkeypatch):
    connection = FakeConnection(elsewhere=[{"table_schema": "legacy", "table_name": "users"}])
    monkeypatch.setattr(migrations, "get_connection", lambda: connection)
    monkeypatch.setattr(migrations, "verify_database_connection", lambda: None)

    with pytest.raises(RuntimeError, match="outside the active schema"):
        migrations.migrate_postgres_schema()

    assert connection.created == []

def test_migration_refuses_nonempty_schema_without_research_os_tables(monkeypatch):
    connection = FakeConnection(existing_tables={"unrelated_table"})
    monkeypatch.setattr(migrations, "get_connection", lambda: connection)
    monkeypatch.setattr(migrations, "verify_database_connection", lambda: None)

    with pytest.raises(RuntimeError, match="no Research OS tables"):
        migrations.migrate_postgres_schema()

    assert connection.created == []


def test_migration_adds_evidence_locator_columns_to_legacy_table(monkeypatch):
    legacy_columns = set(migrations.REQUIRED_COLUMNS["evidence"]) - {
        "source_page_start", "source_page_end", "source_section",
        "source_paragraph", "source_locator", "source_location_status",
        "source_location_method", "source_location_recorded_at",
    }
    connection = FakeConnection(
        existing_tables={"users", "evidence"},
        existing_columns={
            "users": migrations.REQUIRED_COLUMNS["users"],
            "evidence": legacy_columns,
        },
    )
    monkeypatch.setattr(migrations, "get_connection", lambda: connection)
    monkeypatch.setattr(migrations, "verify_database_connection", lambda: None)
    migrations.migrate_postgres_schema()
    added = [statement for statement in connection.created if statement.startswith("ALTER TABLE evidence ADD COLUMN")]
    assert len(added) == 8
    assert any("source_location_status TEXT NOT NULL DEFAULT 'missing'" in statement for statement in added)


def test_migration_rejects_unrelated_missing_evidence_columns_before_additive_changes(monkeypatch):
    legacy_columns = set(migrations.REQUIRED_COLUMNS["evidence"]) - {
        "source_page_start", "source_page_end", "source_section",
        "source_paragraph", "source_locator", "source_location_status",
        "source_location_method", "source_location_recorded_at", "source_title",
    }
    connection = FakeConnection(
        existing_tables={"users", "evidence"},
        existing_columns={
            "users": migrations.REQUIRED_COLUMNS["users"],
            "evidence": legacy_columns,
        },
    )
    monkeypatch.setattr(migrations, "get_connection", lambda: connection)
    monkeypatch.setattr(migrations, "verify_database_connection", lambda: None)
    with pytest.raises(RuntimeError, match="Existing table evidence is incomplete"):
        migrations.migrate_postgres_schema()
    assert connection.created == []



def test_migration_adds_task_budget_usage_counter_to_legacy_table(monkeypatch):
    legacy_task_columns = set(migrations.REQUIRED_COLUMNS["agent_tasks"]) - {"budget_units_used"}
    connection = FakeConnection(
        existing_tables={"users", "agent_tasks"},
        existing_columns={
            "users": migrations.REQUIRED_COLUMNS["users"],
            "agent_tasks": legacy_task_columns,
        },
    )
    monkeypatch.setattr(migrations, "get_connection", lambda: connection)
    monkeypatch.setattr(migrations, "verify_database_connection", lambda: None)

    migrations.migrate_postgres_schema()

    assert any(
        statement.startswith("ALTER TABLE agent_tasks ADD COLUMN budget_units_used")
        and "DEFAULT 0" in statement
        for statement in connection.created
    )



def test_authenticated_evidence_review_table_is_part_of_postgres_bootstrap_contract():
    from app.postgres_migrations import CREATE_TABLES, REQUIRED_COLUMNS

    assert "evidence_relevance_reviews" in REQUIRED_COLUMNS
    required = REQUIRED_COLUMNS["evidence_relevance_reviews"]
    assert {
        "reviewer_user_id",
        "claim_id",
        "evidence_id",
        "attachment_id",
        "quote_verification_id",
        "reviewer_identity",
        "claim_sha256",
        "excerpt_sha256",
        "source_attachment_sha256",
        "extracted_text_sha256",
        "relation",
        "rationale",
    }.issubset(required)
    assert any("CREATE TABLE evidence_relevance_reviews" in statement for statement in CREATE_TABLES)

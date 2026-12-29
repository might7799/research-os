import os
import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "backup_postgres.sh"


def run_backup_validation(tmp_path, verify_url, source_url="postgresql://source:secret@db.example:5432/research"):
    docker = tmp_path / "docker"
    docker.write_text("#!/bin/sh\nprintf invoked > \"$DOCKER_MARKER\"\nexit 23\n")
    docker.chmod(0o755)
    marker = tmp_path / "docker-invoked"
    env = {
        **os.environ,
        "PATH": f"{tmp_path}:{os.environ['PATH']}",
        "DOCKER_MARKER": str(marker),
        "DATABASE_URL": source_url,
        "VERIFY_DATABASE_URL": verify_url,
        "BACKUP_PASSPHRASE": "test-only-passphrase",
        "OUTPUT_FILE": str(tmp_path / "backup.dump.gpg"),
    }
    return subprocess.run(
        ["bash", str(SCRIPT)],
        cwd=REPO_ROOT,
        env=env,
        text=True,
        capture_output=True,
        check=False,
    ), marker


def test_backup_refuses_remote_restore_destination_before_docker(tmp_path):
    result, marker = run_backup_validation(
        tmp_path, "postgresql://user:pass@remote.example:5432/restore_verify"
    )
    assert result.returncode != 0
    assert "host must be loopback" in result.stderr
    assert not marker.exists()


def test_backup_refuses_arbitrary_local_database_before_docker(tmp_path):
    result, marker = run_backup_validation(
        tmp_path, "postgresql://user:pass@127.0.0.1:5432/production"
    )
    assert result.returncode != 0
    assert "exactly restore_verify" in result.stderr
    assert not marker.exists()


def test_backup_refuses_prefixed_database_names_before_docker(tmp_path):
    result, marker = run_backup_validation(
        tmp_path, "postgresql://user:pass@127.0.0.1:5432/research_os_restore_customer"
    )
    assert result.returncode != 0
    assert "exactly restore_verify" in result.stderr
    assert not marker.exists()


def test_backup_refuses_source_database_even_when_loopback_alias_differs(tmp_path):
    result, marker = run_backup_validation(
        tmp_path,
        "postgresql://user:pass@127.0.0.1:5432/restore_verify",
        source_url="postgresql://user:pass@localhost:5432/restore_verify",
    )
    assert result.returncode != 0
    assert "source database" in result.stderr
    assert not marker.exists()


def test_backup_allows_only_named_local_restore_target(tmp_path):
    result, marker = run_backup_validation(
        tmp_path, "postgresql://user:pass@127.0.0.1:5432/restore_verify"
    )
    # Fake Docker exits deliberately after validation accepts the exact target.
    assert result.returncode == 23
    assert marker.read_text() == "invoked"


def test_restore_never_uses_destructive_clean_flags():
    script = SCRIPT.read_text(encoding="utf-8")
    restore_command = next(
        line for line in script.splitlines()
        if line.strip().startswith("pg_restore --exit-on-error")
    )
    assert "--clean" not in restore_command
    assert "--if-exists" not in restore_command
    assert "restore_verify must be an empty disposable database" in script

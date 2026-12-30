import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from app.external_agent_sandbox import (
    SandboxInputError,
    SandboxLimits,
    SandboxUnavailableError,
    probe_sandbox,
    run_sandboxed,
)


pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Docker sandbox is Linux-only")
IMAGE = "research-os-sandbox:ci"


@pytest.fixture(scope="module", autouse=True)
def build_sandbox_image():
    docker = shutil.which("docker")
    if not docker:
        pytest.skip("Docker CLI is unavailable on this host")
    info = subprocess.run([docker, "info"], capture_output=True, text=True, timeout=15, check=False)
    if info.returncode != 0:
        pytest.skip("Docker daemon is unavailable on this host")
    repository_root = Path(__file__).resolve().parents[2]
    built = subprocess.run(
        [docker, "build", "-f", "backend/sandbox/Dockerfile", "-t", IMAGE, "."],
        cwd=repository_root, capture_output=True, text=True, timeout=180, check=False,
    )
    assert built.returncode == 0, built.stderr[-4000:]
    previous_image = os.environ.get("RESEARCH_OS_SANDBOX_IMAGE")
    os.environ["RESEARCH_OS_SANDBOX_IMAGE"] = IMAGE
    yield
    if previous_image is None:
        os.environ.pop("RESEARCH_OS_SANDBOX_IMAGE", None)
    else:
        os.environ["RESEARCH_OS_SANDBOX_IMAGE"] = previous_image


def test_docker_sandbox_capability_probe_succeeds():
    assert probe_sandbox(), "CI host must support the configured, fail-closed Docker sandbox"


def test_sandbox_blocks_network_and_host_filesystem_and_limits_writes(tmp_path):
    host_secret = tmp_path / "host-secret.txt"
    host_secret.write_text("must-not-be-visible", encoding="utf-8")
    script = f"""import os, socket
assert open('/input/fixture.txt').read() == 'fixture'
assert not os.path.exists({str(host_secret)!r})
open('/work/result.txt', 'w').write('ok')
assert os.path.exists('/work/result.txt')
try:
    open('/input/fixture.txt', 'w').write('changed')
except OSError:
    pass
else:
    raise AssertionError('input-writable')
sock = socket.socket()
sock.settimeout(0.2)
assert sock.connect_ex(('1.1.1.1', 53)) != 0
print('isolation-ok')
"""
    result = run_sandboxed(
        ["/usr/local/bin/python", "-c", script],
        input_files={"fixture.txt": "fixture"},
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "isolation-ok"

def test_sandbox_readonly_system_tree_and_bounded_memory():
    result = run_sandboxed(
        [
            "/usr/local/bin/python",
            "-c",
            """try:
    open('/usr/sandbox-write-probe', 'w').write('x')
    print('readonly-missed')
except OSError:
    print('readonly-enforced', flush=True)
try:
    bytearray(700 * 1024 * 1024)
    print('memory-limit-missed')
except MemoryError:
    print('memory-limit-enforced')
""",
        ],
        limits=SandboxLimits(memory_bytes=256 * 1024 * 1024),
    )
    assert "readonly-enforced" in result.stdout
    assert result.returncode == 137 or "memory-limit-enforced" in result.stdout
    assert "memory-limit-missed" not in result.stdout


def test_sandbox_pids_limit_is_enforced():
    result = run_sandboxed(
        [
            "/usr/local/bin/python",
            "-c",
            """import os, signal, time
children = []
try:
    for _ in range(64):
        pid = os.fork()
        if pid == 0:
            time.sleep(5)
            os._exit(0)
        children.append(pid)
except OSError:
    print('pids-limit-enforced')
finally:
    for pid in children:
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    for pid in children:
        try:
            os.waitpid(pid, 0)
        except ChildProcessError:
            pass
assert len(children) < 64
""",
        ],
        limits=SandboxLimits(max_processes=16),
    )
    assert result.returncode == 0, result.stderr
    assert "pids-limit-enforced" in result.stdout


def test_sandbox_wall_timeout_terminates_container():
    result = run_sandboxed(
        ["/usr/local/bin/python", "-c", "import time; time.sleep(10)"],
        limits=SandboxLimits(wall_seconds=0.5, cpu_seconds=3),
    )
    assert result.timed_out
    assert result.returncode != 0


def test_sandbox_rejects_path_traversal_and_invalid_commands():
    with pytest.raises(SandboxInputError):
        run_sandboxed(["/usr/local/bin/python"], input_files={"../escape": "x"})
    with pytest.raises(SandboxInputError):
        run_sandboxed([])
    with pytest.raises(SandboxInputError):
        run_sandboxed(["python"])
    with pytest.raises(SandboxInputError):
        run_sandboxed(["/usr/local/bin/python"], env={"OPENAI_API_KEY": "not-allowed"})


def test_container_enforces_its_deadline_if_host_client_dies(tmp_path):
    docker = shutil.which("docker")
    assert docker
    repository_root = Path(__file__).resolve().parents[2]
    baseline = subprocess.run(
        [docker, "ps", "-q", "--filter", "label=research-os.sandbox.managed=true"],
        capture_output=True, text=True, timeout=10, check=True,
    ).stdout.split()
    child_code = (
        "from app.external_agent_sandbox import SandboxLimits, run_sandboxed; "
        "run_sandboxed(['/usr/local/bin/python','-c','import time; time.sleep(30)'], "
        "limits=SandboxLimits(wall_seconds=2))"
    )
    child_env = os.environ.copy()
    child_env["TMPDIR"] = str(tmp_path)
    host_client = subprocess.Popen(
        [sys.executable, "-c", child_code],
        cwd=repository_root / "backend",
        env=child_env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )

    deadline = time.monotonic() + 10
    current = baseline
    while time.monotonic() < deadline:
        current = subprocess.run(
            [docker, "ps", "-q", "--filter", "label=research-os.sandbox.managed=true"],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout.split()
        if len(current) > len(baseline):
            break
        if host_client.poll() is not None:
            break
        time.sleep(0.05)

    assert len(current) > len(baseline), "sandbox container did not start"
    host_client.kill()
    host_client.wait(timeout=5)

    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        current = subprocess.run(
            [docker, "ps", "-q", "--filter", "label=research-os.sandbox.managed=true"],
            capture_output=True, text=True, timeout=10, check=True,
        ).stdout.split()
        if len(current) <= len(baseline):
            break
        time.sleep(0.2)
    assert len(current) <= len(baseline), "container survived after its in-container wall deadline"

    from app.external_agent_sandbox import _cleanup_stale_sandbox_tempdirs
    _cleanup_stale_sandbox_tempdirs(root=tmp_path, max_age_seconds=0)
    assert not list(tmp_path.glob("research-os-sandbox-*"))


def test_sandbox_fails_closed_when_docker_is_missing(monkeypatch):
    monkeypatch.setattr("app.external_agent_sandbox.shutil.which", lambda _name: None)
    with pytest.raises(SandboxUnavailableError):
        run_sandboxed(["/usr/local/bin/python"])

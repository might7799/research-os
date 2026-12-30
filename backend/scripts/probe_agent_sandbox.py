#!/usr/bin/env python3
"""Probe Linux sandbox primitives on a disposable CI runner.

This is a capability test, NOT an execution sandbox for untrusted code.
It deliberately runs only a fixed probe program while the host root is mounted
read-only; it does not expose a handler/task execution interface.
"""
from __future__ import annotations

import json
import os
import resource
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path


def namespace_id(name: str) -> str:
    return os.readlink(f"/proc/self/ns/{name}")


def _set_limit(which: int, soft: int, hard: int) -> None:
    resource.setrlimit(which, (soft, hard))


def probe_rlimits() -> dict[str, bool]:
    memory_limit = 256 * 1024 * 1024
    memory = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; "
            "\ntry: bytearray(512 * 1024 * 1024); print('UNLIMITED'); sys.exit(1)"
            "\nexcept MemoryError: print('LIMITED'); sys.exit(0)",
        ],
        text=True,
        capture_output=True,
        timeout=5,
        preexec_fn=lambda: _set_limit(resource.RLIMIT_AS, memory_limit, memory_limit),
        check=False,
    )
    memory_enforced = memory.returncode == 0 and "LIMITED" in memory.stdout

    cpu = subprocess.run(
        [sys.executable, "-c", "while True: pass"],
        text=True,
        capture_output=True,
        timeout=4,
        preexec_fn=lambda: _set_limit(resource.RLIMIT_CPU, 1, 1),
        check=False,
    )
    cpu_enforced = cpu.returncode in (-signal.SIGXCPU, -signal.SIGKILL, 128 + signal.SIGXCPU)
    return {"rlimit_as_enforced": memory_enforced, "rlimit_cpu_enforced": cpu_enforced}


def probe_process_group_kill() -> bool:
    with tempfile.TemporaryDirectory(prefix="research-os-pgid-") as directory:
        pid_file = Path(directory) / "child.pid"
        child_code = (
            "import subprocess,sys,time; "
            "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
            "open(sys.argv[1],'w').write(str(p.pid)); time.sleep(60)"
        )
        parent = subprocess.Popen(
            [sys.executable, "-c", child_code, str(pid_file)],
            start_new_session=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            deadline = time.monotonic() + 3
            while not pid_file.exists() and time.monotonic() < deadline:
                time.sleep(0.02)
            if not pid_file.exists():
                return False
            child_pid = int(pid_file.read_text())
            os.killpg(parent.pid, signal.SIGKILL)
            parent.wait(timeout=2)
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                try:
                    status = Path(f"/proc/{child_pid}/status").read_text()
                    if "\nState:\tZ" in status:
                        return True
                except FileNotFoundError:
                    return True
                time.sleep(0.02)
            return False
        finally:
            try:
                os.killpg(parent.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            try:
                parent.wait(timeout=1)
            except subprocess.TimeoutExpired:
                pass




def probe_docker_runtime(host_namespaces: dict[str, str]) -> dict[str, object]:
    """Exercise container-engine isolation; no host paths or secrets are mounted."""
    docker = shutil.which("docker")
    result: dict[str, object] = {"docker": docker, "available": False}
    if not docker:
        return result
    version = subprocess.run(
        [docker, "version", "--format", "{{.Server.Version}}"],
        text=True, capture_output=True, timeout=10, check=False,
    )
    if version.returncode != 0:
        result["daemon_error"] = version.stderr[-1000:]
        return result
    result["server_version"] = version.stdout.strip()
    pull = subprocess.run(
        [docker, "pull", "python:3.12-slim"],
        text=True, capture_output=True, timeout=180, check=False,
    )
    if pull.returncode != 0:
        result["image_pull_error"] = pull.stderr[-1000:]
        return result
    result["image"] = "python:3.12-slim"

    host_marker = Path(tempfile.gettempdir()) / f"research-os-docker-host-{uuid.uuid4().hex}"
    host_marker.write_text("host-only")
    marker_name = f"research-os-docker-marker-{uuid.uuid4().hex}"
    sandbox_marker = Path(tempfile.gettempdir()) / marker_name
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("0.0.0.0", 0))
    listener.listen(1)
    port = listener.getsockname()[1]
    code = r"""
import json, os, socket, sys
host_marker, marker_name, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
names = {n: os.readlink('/proc/self/ns/' + n) for n in ('mnt','pid','net','ipc','uts','user')}
try:
    with open(host_marker, 'r', encoding='utf-8'): host_marker_visible = True
except FileNotFoundError:
    host_marker_visible = False
try:
    with open('/tmp/' + marker_name, 'w', encoding='utf-8') as f: f.write('container-only')
    tmp_write_allowed = True
except OSError:
    tmp_write_allowed = False
try:
    fd = os.open('/usr/local/bin/.research-os-write-probe', os.O_WRONLY | os.O_CREAT, 0o600)
    os.close(fd)
    root_write_allowed = True
except OSError:
    root_write_allowed = False
try:
    with socket.create_connection(('host.docker.internal', port), timeout=0.5):
        host_network_reachable = True
except OSError:
    host_network_reachable = False
status = open('/proc/self/status', encoding='utf-8').read()
cap_eff = next((x.split()[1] for x in status.splitlines() if x.startswith('CapEff:')), None)
no_new_privs = next((x.split()[1] for x in status.splitlines() if x.startswith('NoNewPrivs:')), None)
def read(path):
    try: return open(path, encoding='utf-8').read().strip()
    except OSError: return None
print(json.dumps({
    'namespaces': names,
    'host_marker_visible': host_marker_visible,
    'tmp_write_allowed': tmp_write_allowed,
    'root_write_allowed': root_write_allowed,
    'host_network_reachable': host_network_reachable,
    'cap_eff': cap_eff,
    'no_new_privs': no_new_privs,
    'memory_max': read('/sys/fs/cgroup/memory.max'),
    'cpu_max': read('/sys/fs/cgroup/cpu.max'),
    'pids_max': read('/sys/fs/cgroup/pids.max')
}, sort_keys=True))
"""
    command = [
        docker, "run", "--rm",
        "--network", "none",
        "--add-host", "host.docker.internal:host-gateway",
        "--memory", "256m", "--memory-swap", "256m",
        "--cpus", "0.5", "--pids-limit", "64",
        "--read-only",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m",
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--entrypoint", "python",
        "python:3.12-slim",
        "-I", "-c", code, str(host_marker), marker_name, str(port),
    ]
    try:
        completed = subprocess.run(command, text=True, capture_output=True, timeout=60, check=False)
    finally:
        listener.close()
    result["container_exit_code"] = completed.returncode
    try:
        isolated = json.loads(completed.stdout.strip().splitlines()[-1]) if completed.returncode == 0 else {}
    except (ValueError, IndexError):
        isolated = {}
    result["isolated_probe"] = isolated
    result["stderr"] = completed.stderr[-2000:] if completed.returncode != 0 else ""
    namespace_results = {
        name: bool(isolated.get("namespaces", {}).get(name))
        and isolated.get("namespaces", {}).get(name) != host_id
        for name, host_id in host_namespaces.items()
        if name in {"mnt", "pid", "net", "ipc", "uts"}
    }
    result["namespace_isolation"] = namespace_results
    try:
        quota, period = (int(part) for part in str(isolated.get("cpu_max", "")).split())
        cpu_limited = period > 0 and 0 < quota <= period // 2
    except (ValueError, TypeError):
        cpu_limited = False
    try:
        memory_limited = int(str(isolated.get("memory_max"))) == 256 * 1024 * 1024
    except (ValueError, TypeError):
        memory_limited = False
    pids_limited = isolated.get("pids_max") == "64"
    result["host_marker_preserved_on_host"] = host_marker.exists()
    result["sandbox_marker_absent_after_exit"] = not sandbox_marker.exists()
    host_marker.unlink(missing_ok=True)
    result["resource_limits"] = {
        "memory_cgroup_enforced": memory_limited,
        "cpu_cgroup_enforced": cpu_limited,
        "pids_cgroup_enforced": pids_limited,
    }

    # Verify that stopping a container removes its entire PID namespace/cgroup.
    name = f"research-os-kill-probe-{uuid.uuid4().hex[:12]}"
    child_code = "import subprocess,sys,time; subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); time.sleep(60)"
    start = subprocess.run(
        [docker, "run", "-d", "--name", name, "--network", "none",
         "--pids-limit", "64", "--entrypoint", "python", "python:3.12-slim",
         "-c", child_code],
        text=True, capture_output=True, timeout=30, check=False,
    )
    killed = False
    if start.returncode == 0:
        stopped = subprocess.run([docker, "kill", name], text=True, capture_output=True, timeout=10, check=False)
        waited = subprocess.run([docker, "wait", name], text=True, capture_output=True, timeout=10, check=False)
        inspect = subprocess.run([docker, "inspect", "--format", "{{.State.Running}}", name],
                                 text=True, capture_output=True, timeout=10, check=False)
        killed = stopped.returncode == 0 and waited.returncode == 0 and inspect.returncode == 0 and inspect.stdout.strip() == "false"
        subprocess.run([docker, "rm", "-f", name], text=True, capture_output=True, timeout=10, check=False)
    result["container_process_tree_kill"] = killed

    result["mandatory_passed"] = (
        completed.returncode == 0
        and len(namespace_results) == 5 and all(namespace_results.values())
        and isolated.get("host_marker_visible") is False
        and isolated.get("tmp_write_allowed") is True
        and isolated.get("root_write_allowed") is False
        and isolated.get("host_network_reachable") is False
        and isolated.get("cap_eff") == "0000000000000000"
        and isolated.get("no_new_privs") == "1"
        and result["host_marker_preserved_on_host"] is True
        and result["sandbox_marker_absent_after_exit"] is True
        and memory_limited and cpu_limited and pids_limited and killed
    )
    result["available"] = True
    return result


def main() -> int:
    bwrap = shutil.which("bwrap")
    unshare = shutil.which("unshare")
    report: dict[str, object] = {
        "probe_kind": "capability_only_not_production_sandbox",
        "unshare": unshare,
        "platform": sys.platform,
        "kernel": os.uname().release,
        "bubblewrap": bwrap,
        "cgroup_v2_controllers": None,
        "cgroup_root_writable": os.access("/sys/fs/cgroup", os.W_OK),
    }
    try:
        report["cgroup_v2_controllers"] = Path("/sys/fs/cgroup/cgroup.controllers").read_text().strip()
    except OSError:
        pass

    report["rlimits"] = probe_rlimits()
    report["process_group_kill"] = probe_process_group_kill()
    report["docker_sandbox"] = probe_docker_runtime({
        name: namespace_id(name) for name in ("mnt", "pid", "net", "ipc", "uts", "user")
    })

    if not bwrap:
        print(json.dumps(report, indent=2, sort_keys=True))
        return 2

    host_namespaces = {
        name: namespace_id(name)
        for name in ("user", "mnt", "pid", "net", "ipc", "uts")
    }
    host_marker = Path(tempfile.gettempdir()) / f"research-os-host-marker-{uuid.uuid4().hex}"
    host_marker.write_text("host-only")
    sandbox_marker_name = f"research-os-sandbox-marker-{uuid.uuid4().hex}"
    sandbox_marker = Path(tempfile.gettempdir()) / sandbox_marker_name

    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    port = listener.getsockname()[1]

    probe_program = r"""
import json, os, socket, sys
host_marker, marker_name, port = sys.argv[1], sys.argv[2], int(sys.argv[3])
names = {n: os.readlink('/proc/self/ns/' + n) for n in ('user','mnt','pid','net','ipc','uts')}
try:
    with open(host_marker, 'r', encoding='utf-8') as f: host_marker_visible = True
except FileNotFoundError:
    host_marker_visible = False
try:
    with open('/tmp/' + marker_name, 'w', encoding='utf-8') as f: f.write('sandbox-only')
    tmp_write_allowed = True
except OSError:
    tmp_write_allowed = False
try:
    fd = os.open('/etc/hostname', os.O_WRONLY | os.O_APPEND)
    os.close(fd)
    root_write_allowed = True
except OSError:
    root_write_allowed = False
try:
    with socket.create_connection(('127.0.0.1', port), timeout=0.5):
        host_network_reachable = True
except OSError:
    host_network_reachable = False
print(json.dumps({
    'namespaces': names,
    'host_marker_visible': host_marker_visible,
    'tmp_write_allowed': tmp_write_allowed,
    'root_write_allowed': root_write_allowed,
    'host_network_reachable': host_network_reachable
}, sort_keys=True))
"""
    command = [
        unshare or "unshare",
        "--user", "--map-root-user", "--net", "--fork",
        bwrap,
        "--die-with-parent",
        "--new-session",
        "--unshare-pid",
        "--unshare-ipc",
        "--unshare-uts",
        "--ro-bind", "/", "/",
        "--dev", "/dev",
        "--proc", "/proc",
        "--tmpfs", "/tmp",
        "--chdir", "/tmp",
        "--clearenv",
        "--setenv", "PATH", os.environ.get("PATH", "/usr/bin:/bin"),
        "--setenv", "HOME", "/tmp",
        "--",
        sys.executable,
        "-I",
        "-c",
        probe_program,
        str(host_marker),
        sandbox_marker_name,
        str(port),
    ]
    try:
        completed = subprocess.run(command, text=True, capture_output=True, timeout=15, check=False)
    finally:
        listener.close()

    report["bubblewrap_exit_code"] = completed.returncode
    if completed.returncode == 0:
        try:
            isolated = json.loads(completed.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            isolated = {"probe_output_parse_failed": True, "stderr": completed.stderr[-2000:]}
    else:
        isolated = {"sandbox_start_failed": True, "stderr": completed.stderr[-2000:]}
    report["isolated_probe"] = isolated
    isolated_namespaces = isolated.get("namespaces", {})
    report["namespace_isolation"] = {
        name: bool(isolated_namespaces.get(name)) and isolated_namespaces.get(name) != host_id
        for name, host_id in host_namespaces.items()
    }
    report["host_marker_preserved_on_host"] = host_marker.exists()
    report["sandbox_marker_absent_after_exit"] = not sandbox_marker.exists()
    host_marker.unlink(missing_ok=True)

    bwrap_mandatory = (
        completed.returncode == 0
        and all(report["namespace_isolation"].values())
        and isolated.get("host_marker_visible") is False
        and isolated.get("tmp_write_allowed") is True
        and isolated.get("root_write_allowed") is False
        and isolated.get("host_network_reachable") is False
        and report["host_marker_preserved_on_host"] is True
        and report["sandbox_marker_absent_after_exit"] is True
        and report["rlimits"]["rlimit_as_enforced"] is True
        and report["rlimits"]["rlimit_cpu_enforced"] is True
        and report["process_group_kill"] is True
    )
    mandatory = bool(bwrap_mandatory or report["docker_sandbox"].get("mandatory_passed"))
    report["bubblewrap_mandatory_passed"] = bool(bwrap_mandatory)
    report["mandatory_capabilities_passed"] = mandatory
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0 if mandatory else 1


if __name__ == "__main__":
    raise SystemExit(main())

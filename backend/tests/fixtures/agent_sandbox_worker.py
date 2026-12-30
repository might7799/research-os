"""Disposable integration-test worker. Never use as a production research agent."""
import json
import os
import socket
import sys
import time

if len(sys.argv) > 1 and sys.argv[1] == "no-read":
    # Deliberately do not consume stdin: the parent must still enforce timeout.
    time.sleep(30)
    raise SystemExit(0)

task = json.load(sys.stdin)
mode = task.get("mode", "probe")

if mode == "sleep":
    time.sleep(float(task.get("seconds", 30)))
    print(json.dumps({"slept": True}))
elif mode == "flood":
    sys.stdout.write("X" * int(task.get("bytes", 100000)))
    sys.stdout.flush()
elif mode == "flood-split":
    # Exercise the aggregate stdout+stderr budget, not only per-stream caps.
    size = int(task.get("bytes", 100000))
    sys.stdout.write("O" * (size // 2))
    sys.stdout.flush()
    sys.stderr.write("E" * (size - size // 2))
    sys.stderr.flush()
else:
    try:
        with open(task["host_marker"], encoding="utf-8"):
            host_marker_visible = True
    except FileNotFoundError:
        host_marker_visible = False
    with open("/tmp/" + task["marker_name"], "w", encoding="utf-8") as handle:
        handle.write("private")
    try:
        with socket.create_connection(("host.docker.internal", int(task["port"])), timeout=0.5):
            host_network_reachable = True
    except OSError:
        host_network_reachable = False
    status = open("/proc/self/status", encoding="utf-8").read()
    cap_eff = next(x.split()[1] for x in status.splitlines() if x.startswith("CapEff:"))
    no_new_privs = next(x.split()[1] for x in status.splitlines() if x.startswith("NoNewPrivs:"))

    def read(path):
        try:
            return open(path, encoding="utf-8").read().strip()
        except OSError:
            return None

    root_read_only = bool(os.statvfs("/").f_flag & os.ST_RDONLY)
    namespaces = {name: os.readlink("/proc/self/ns/" + name) for name in ("mnt", "pid", "net", "ipc", "uts")}
    print(json.dumps({
        "echo": task.get("echo"),
        "host_marker_visible": host_marker_visible,
        "tmp_write_allowed": True,
        "host_network_reachable": host_network_reachable,
        "cap_eff": cap_eff,
        "no_new_privs": no_new_privs,
        "root_read_only": root_read_only,
        "memory_max": read("/sys/fs/cgroup/memory.max"),
        "cpu_max": read("/sys/fs/cgroup/cpu.max"),
        "pids_max": read("/sys/fs/cgroup/pids.max"),
        "namespaces": namespaces,
        "host_environment_sentinel": os.environ.get("RESEARCH_OS_SANDBOX_HOST_SENTINEL"),
    }, sort_keys=True))

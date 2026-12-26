"""Ensures only a single Traductor tray instance runs at once, replacing stale background instances."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time

from traductor.adapters.youtube.speed_bridge import (
    DEFAULT_BRIDGE_PORT,
    request_previous_bridge_shutdown,
)


def _is_port_in_use(port: int, host: str = "127.0.0.1") -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.25)
        return sock.connect_ex((host, port)) == 0


def _terminate_stale_windows_traductor_processes() -> None:
    """Terminate older detached python/pythonw `-m traductor` processes without touching ancestors."""
    my_pid = os.getpid()
    ps_script = (
        "Get-CimInstance Win32_Process | "
        "Select-Object ProcessId,ParentProcessId,Name,CommandLine | ConvertTo-Json -Compress"
    )
    try:
        raw = subprocess.check_output(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            text=True,
            timeout=5.0,
            creationflags=0x08000000,  # CREATE_NO_WINDOW: "Hidden" alone shows a console for an instant
        ).strip()
        if not raw:
            return
        rows = json.loads(raw)
        if isinstance(rows, dict):
            rows = [rows]
    except Exception:
        return

    parent_map: dict[int, int] = {}
    for row in rows:
        try:
            pid = int(row.get("ProcessId") or 0)
            ppid = int(row.get("ParentProcessId") or 0)
            if pid > 0:
                parent_map[pid] = ppid
        except Exception:
            continue

    # Build protected set: current process + all its ancestors (venv pythonw stub, uv, shell, etc.)
    protected: set[int] = set()
    cur = my_pid
    for _ in range(16):
        if cur <= 0 or cur in protected:
            break
        protected.add(cur)
        cur = parent_map.get(cur, 0)

    # Also protect direct children of current process
    for pid, ppid in parent_map.items():
        if ppid == my_pid:
            protected.add(pid)

    stale_pids: list[int] = []
    for row in rows:
        try:
            pid = int(row.get("ProcessId") or 0)
            if pid <= 0 or pid in protected:
                continue
            name = str(row.get("Name") or "").lower()
            cmd = str(row.get("CommandLine") or "").lower()
            is_python = name in ("python.exe", "pythonw.exe", "traductor.exe")
            is_traductor_app = (
                "-m traductor" in cmd
                or "\\scripts\\traductor" in cmd
                or "traductor.exe" in name
            )
            is_cli_one_shot = "--doctor" in cmd or "--preload-models" in cmd or "pytest" in cmd
            if is_python and is_traductor_app and not is_cli_one_shot:
                stale_pids.append(pid)
        except Exception:
            continue

    for pid in stale_pids:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2.0,
                check=False,
            )
        except Exception:
            pass


def ensure_single_traductor_instance(bridge_port: int = DEFAULT_BRIDGE_PORT) -> None:
    """Gracefully shut down any older Traductor instance and wait for the bridge port to free."""
    if _is_port_in_use(bridge_port):
        request_previous_bridge_shutdown(port=bridge_port, timeout_sec=1.0)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline and _is_port_in_use(bridge_port):
            time.sleep(0.08)

    if sys.platform == "win32":
        _terminate_stale_windows_traductor_processes()

    deadline = time.monotonic() + 1.2
    while time.monotonic() < deadline and _is_port_in_use(bridge_port):
        time.sleep(0.08)

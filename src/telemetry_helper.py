"""
telemetry_helper.py — VigiLAN Host System Metrics Collector & CSV Audit Logger.

Extracts real-time CPU, memory, network throughput, active TCP socket count,
and foreground user-space GUI applications using `psutil` and Win32 APIs,
then persists telemetry records to a structured CSV audit log.
"""

import csv
import ctypes
import os
import time
from ctypes import wintypes
from datetime import datetime
from typing import Any, Dict, List, Tuple

import psutil

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_LOG_PATH = os.path.join(BASE_DIR, "logs", "lab_telemetry_log.csv")

CSV_HEADERS = [
    "timestamp",
    "client_id",
    "cpu_percent",
    "ram_percent",
    "up_kbps",
    "down_kbps",
    "established_tcp",
    "active_apps",
]

# Built-in Windows shell/overlay executables that should not be reported as user apps
WINDOWS_SHELL_EXCLUSIONS = {
    "TextInputHost.exe",
    "ShellExperienceHost.exe",
    "StartMenuExperienceHost.exe",
    "SearchHost.exe",
    "SystemSettings.exe",
    "LockApp.exe",
    "Widgets.exe",
}

# State cache for calculating delta network throughput (kbps)
_prev_net_counters: Tuple[float, int, int] = (
    time.time(),
    psutil.net_io_counters().bytes_sent,
    psutil.net_io_counters().bytes_recv,
)


def get_visible_user_apps(limit: int = 5) -> List[str]:
    """Enumerate visible top-level GUI windows to identify active user applications."""
    if os.name != "nt":
        # Fallback for Linux/macOS environments
        apps: List[str] = []
        for proc in psutil.process_iter(["name"]):
            try:
                name = proc.info.get("name")
                if name and name not in apps:
                    apps.append(name)
                if len(apps) >= limit:
                    break
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        return apps

    user32 = ctypes.windll.user32
    visible_apps: List[str] = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def enum_callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True

        title_len = user32.GetWindowTextLengthW(hwnd)
        if title_len == 0:
            return True

        pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value:
            return True

        try:
            proc_name = psutil.Process(pid.value).name()
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            return True

        if proc_name in WINDOWS_SHELL_EXCLUSIONS:
            return True

        # Resolve UWP / Microsoft Store app window titles (e.g., WhatsApp)
        if proc_name == "ApplicationFrameHost.exe":
            title_buf = ctypes.create_unicode_buffer(title_len + 1)
            user32.GetWindowTextW(hwnd, title_buf, title_len + 1)
            label = f"{title_buf.value} (UWP)" if title_buf.value else proc_name
        else:
            label = proc_name

        if label not in visible_apps:
            visible_apps.append(label)
        return True

    user32.EnumWindows(WNDENUMPROC(enum_callback), 0)
    return visible_apps[:limit]


def collect_system_metrics(client_id: str) -> Dict[str, Any]:
    """Sample current workstation performance metrics and return a telemetry dict.

    TODO (Module Owner - Telemetry & Data Logging):
    1. Refine `WINDOWS_SHELL_EXCLUSIONS` if additional system overlays appear during
       testing, and optionally prioritize apps by memory/CPU usage.
    2. Verify network delta throughput calculation (`up_kbps`, `down_kbps`) across
       multiple intervals so spikes on first sample are smoothed accurately.
    """
    global _prev_net_counters

    # 1. CPU & RAM utilisation
    cpu_pct = round(psutil.cpu_percent(interval=None), 1)
    ram_pct = round(psutil.virtual_memory().percent, 1)

    # 2. Network throughput delta (kbps)
    now = time.time()
    net_now = psutil.net_io_counters()
    prev_time, prev_sent, prev_recv = _prev_net_counters
    elapsed = max(now - prev_time, 0.1)

    up_kbps = round(((net_now.bytes_sent - prev_sent) * 8) / (elapsed * 1000), 2)
    down_kbps = round(((net_now.bytes_recv - prev_recv) * 8) / (elapsed * 1000), 2)
    _prev_net_counters = (now, net_now.bytes_sent, net_now.bytes_recv)

    # 3. Count ESTABLISHED TCP connections
    established_count = 0
    try:
        for conn in psutil.net_connections(kind="tcp"):
            if conn.status == psutil.CONN_ESTABLISHED:
                established_count += 1
    except (psutil.AccessDenied, psutil.NoSuchProcess):
        established_count = -1

    # 4. Collect foreground user-space GUI applications
    seen_apps = get_visible_user_apps(limit=5)

    return {
        "type": "TELEMETRY",
        "client_id": client_id,
        "cpu": cpu_pct,
        "ram": ram_pct,
        "up_kbps": max(up_kbps, 0.0),
        "down_kbps": max(down_kbps, 0.0),
        "established": established_count,
        "apps": seen_apps,
    }


def append_telemetry_csv(
    telemetry: Dict[str, Any], filepath: str = DEFAULT_LOG_PATH
) -> None:
    """Append a single telemetry snapshot to a structured CSV audit file.

    TODO (Module Owner - Telemetry & Data Logging):
    - Ensure parent directories exist automatically (`os.makedirs`).
    - Write CSV header row only when creating a new/empty file.
    - Format `active_apps` list cleanly (e.g. semicolon-separated string).
    """
    os.makedirs(os.path.dirname(filepath) or ".", exist_ok=True)
    file_exists = os.path.isfile(filepath) and os.path.getsize(filepath) > 0

    with open(filepath, mode="a", newline="", encoding="utf-8") as csv_file:
        writer = csv.writer(csv_file)
        if not file_exists:
            writer.writerow(CSV_HEADERS)

        writer.writerow(
            [
                datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                telemetry.get("client_id", "UNKNOWN"),
                telemetry.get("cpu", 0.0),
                telemetry.get("ram", 0.0),
                telemetry.get("up_kbps", 0.0),
                telemetry.get("down_kbps", 0.0),
                telemetry.get("established", 0),
                "; ".join(telemetry.get("apps", [])),
            ]
        )
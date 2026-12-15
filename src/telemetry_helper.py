"""
telemetry_helper.py — VigiLAN Host System Metrics Collector & CSV Audit Logger.

Extracts real-time CPU, memory, network throughput, active TCP socket count,
and foreground user-space GUI applications using `psutil` and Win32 APIs,
then persists telemetry records to a structured CSV audit log.
"""

from collections import defaultdict
import csv
import ctypes
import os
import threading
import time
from ctypes import wintypes
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import psutil

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_LOG_PATH = os.path.join(BASE_DIR, "logs", "lab_telemetry_log.csv")
TOP_APPS_LIMIT = 5
MIN_NET_SAMPLE_INTERVAL = 0.5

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

_metrics_lock = threading.Lock()
_csv_lock = threading.Lock()
_prev_net_counters: Optional[Tuple[float, int, int]] = None
_cpu_primed = False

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

def _sample_network_kbps() -> Tuple[float, float]:
    global _prev_net_counters

    net_now = psutil.net_io_counters()
    if net_now is None:
        return 0.0, 0.0

    now = time.monotonic()
    with _metrics_lock:
        prev = _prev_net_counters
        _prev_net_counters = (now, net_now.bytes_sent, net_now.bytes_recv)

    if prev is None:
        return 0.0, 0.0

    prev_time, prev_sent, prev_recv = prev
    elapsed = now - prev_time
    if elapsed < MIN_NET_SAMPLE_INTERVAL:
        return 0.0, 0.0

    delta_sent = max(net_now.bytes_sent - prev_sent, 0)
    delta_recv = max(net_now.bytes_recv - prev_recv, 0)
    up_kbps = round((delta_sent * 8) / (elapsed * 1000), 2)
    down_kbps = round((delta_recv * 8) / (elapsed * 1000), 2)
    return up_kbps, down_kbps


def _collect_top_apps(limit: int = TOP_APPS_LIMIT) -> List[str]:
    try:
        current_user = getpass.getuser().lower()
    except OSError:
        current_user = ""

    rss_by_app: Dict[str, int] = defaultdict(int)
    display_names: Dict[str, str] = {}

    for proc in psutil.process_iter(["name", "memory_info", "username"]):
        try:
            name = proc.info.get("name")
            mem_info = proc.info.get("memory_info")
            username = proc.info.get("username")
            if not name or mem_info is None:
                continue

            lower_name = name.lower()
            if lower_name in IGNORED_PROCESSES:
                continue

            if current_user:
                if not username or username.split("\\")[-1].lower() != current_user:
                    continue

            rss_by_app[lower_name] += mem_info.rss
            display_names.setdefault(lower_name, name)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    ranked = sorted(rss_by_app.items(), key=lambda item: (-item[1], item[0]))
    return [display_names[key] for key, _ in ranked[:limit]]


def collect_system_metrics(client_id: str) -> Dict[str, Any]:
    global _cpu_primed

    with _metrics_lock:
        needs_prime = not _cpu_primed
        _cpu_primed = True

    cpu_pct = round(psutil.cpu_percent(interval=0.1 if needs_prime else None), 1)
    ram_pct = round(psutil.virtual_memory().percent, 1)
    up_kbps, down_kbps = _sample_network_kbps()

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
        "up_kbps": up_kbps,
        "down_kbps": down_kbps,
        "established": established_count,
        "apps": top_apps,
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

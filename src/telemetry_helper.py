"""
telemetry_helper.py — VigiLAN Host System Metrics Collector & CSV Audit Logger.

Extracts real-time CPU, memory, network throughput, active TCP socket count,
visible user applications (including active browser tab titles), and mounted
removable USB storage devices using `psutil` and Win32 APIs, and persists
records to a structured CSV audit log.
"""

import csv
import ctypes
import os
import sys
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
    "usb_drives",
]

# Windows shell host processes that should not be reported as user apps
WINDOWS_SHELL_EXCLUSIONS = {
    "TextInputHost.exe",
    "ShellExperienceHost.exe",
    "StartMenuExperienceHost.exe",
    "SearchHost.exe",
    "SystemSettings.exe",
    "LockApp.exe",
    "Widgets.exe",
}

# Mapping of browser executables to short display labels and window title suffixes
BROWSER_LABELS: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "msedge.exe": ("Edge", (" - Microsoft Edge",)),
    "chrome.exe": ("Chrome", (" - Google Chrome",)),
    "firefox.exe": ("Firefox", (" — Mozilla Firefox", " - Mozilla Firefox")),
    "brave.exe": ("Brave", (" - Brave",)),
    "opera.exe": ("Opera", (" - Opera",)),
    "vivaldi.exe": ("Vivaldi", (" - Vivaldi",)),
    "arc.exe": ("Arc", (" - Arc",)),
}

# State cache for calculating delta network throughput (kbps)
_prev_net_counters: Tuple[float, int, int] = (
    time.time(),
    psutil.net_io_counters().bytes_sent,
    psutil.net_io_counters().bytes_recv,
)


def _format_window_label(proc_name: str, raw_title: str, max_title_len: int = 28) -> str:
    """Format executable name and window title into a concise monitoring label."""
    clean_title = raw_title.replace("\u200b", "").strip()
    proc_lower = proc_name.lower()

    # 1. Browser processes: extract the active tab page title
    if proc_lower in BROWSER_LABELS:
        short_browser, suffixes = BROWSER_LABELS[proc_lower]
        for suffix in suffixes:
            if clean_title.endswith(suffix):
                clean_title = clean_title[: -len(suffix)].strip()
                break
        if len(clean_title) > max_title_len:
            clean_title = clean_title[: max_title_len - 3].rstrip() + "..."
        return f"{short_browser}: {clean_title}" if clean_title else proc_name

    # 2. UWP / Microsoft Store apps hosted inside ApplicationFrameHost.exe
    if proc_lower == "applicationframehost.exe":
        if len(clean_title) > max_title_len:
            clean_title = clean_title[: max_title_len - 3].rstrip() + "..."
        return f"{clean_title} (UWP)" if clean_title else proc_name

    return proc_name


def get_visible_user_apps(limit: int = 5) -> List[str]:
    """Return visible top-level user applications in Z-order (foreground first)."""
    if sys.platform != "win32":
        seen: List[str] = []
        for proc in psutil.process_iter(["name"]):
            try:
                name = proc.info.get("name")
                if name and name not in seen:
                    seen.append(name)
                if len(seen) >= limit:
                    break
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        return seen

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

        title_buf = ctypes.create_unicode_buffer(title_len + 1)
        user32.GetWindowTextW(hwnd, title_buf, title_len + 1)
        raw_title = title_buf.value

        # Ignore Windows desktop shell canvas ("Program Manager") under explorer.exe
        if proc_name.lower() == "explorer.exe" and raw_title == "Program Manager":
            return True

        label = _format_window_label(proc_name, raw_title)
        if label not in visible_apps:
            visible_apps.append(label)
        return True

    user32.EnumWindows(WNDENUMPROC(enum_callback), 0)
    return visible_apps[:limit]


def get_connected_usb_drives() -> List[str]:
    """Detect mounted removable USB storage drives (flash drives / external media)."""
    usb_drives: List[str] = []
    try:
        partitions = psutil.disk_partitions(all=False)
    except OSError:
        return usb_drives

    for part in partitions:
        opts_lower = (part.opts or "").lower()
        is_removable = "removable" in opts_lower

        if not is_removable and sys.platform == "win32":
            try:
                drive_type = ctypes.windll.kernel32.GetDriveTypeW(
                    ctypes.c_wchar_p(part.mountpoint)
                )
                # 2 == DRIVE_REMOVABLE
                is_removable = drive_type == 2
            except Exception:
                is_removable = False

        if not is_removable:
            continue

        drive_letter = part.mountpoint.rstrip("\\/")
        vol_label = "NO_LABEL"

        if sys.platform == "win32":
            try:
                vol_buf = ctypes.create_unicode_buffer(261)
                ok = ctypes.windll.kernel32.GetVolumeInformationW(
                    ctypes.c_wchar_p(part.mountpoint),
                    vol_buf,
                    261,
                    None,
                    None,
                    None,
                    None,
                    0,
                )
                if ok and vol_buf.value.strip():
                    vol_label = vol_buf.value.strip()
            except Exception:
                pass

        entry = f"USB {drive_letter} ({vol_label})"
        if entry not in usb_drives:
            usb_drives.append(entry)

    return usb_drives


def collect_system_metrics(client_id: str) -> Dict[str, Any]:
    """Sample current workstation performance metrics and return a telemetry dict."""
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

    # 4. Collect visible user-facing apps & mounted removable USB drives
    seen_apps = get_visible_user_apps(limit=5)
    usb_drives = get_connected_usb_drives()

    return {
        "type": "TELEMETRY",
        "client_id": client_id,
        "cpu": cpu_pct,
        "ram": ram_pct,
        "up_kbps": max(up_kbps, 0.0),
        "down_kbps": max(down_kbps, 0.0),
        "established": established_count,
        "apps": seen_apps,
        "usb_drives": usb_drives,
    }


def append_telemetry_csv(
    telemetry: Dict[str, Any], filepath: str = DEFAULT_LOG_PATH
) -> None:
    """Append a single telemetry snapshot to a structured CSV audit file."""
    os.makedirs(os.path.dirname(filepath) or ".", exist_ok=True)
    expected_header = ",".join(CSV_HEADERS)

    # Rotate older schema log file automatically if column layout changed
    if os.path.isfile(filepath) and os.path.getsize(filepath) > 0:
        with open(filepath, mode="r", encoding="utf-8") as check_file:
            first_line = check_file.readline().strip()
        if first_line != expected_header:
            legacy_path = filepath.replace(".csv", "_legacy.csv")
            if os.path.exists(legacy_path):
                os.remove(legacy_path)
            os.rename(filepath, legacy_path)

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
                "; ".join(telemetry.get("usb_drives", [])),
            ]
        )
"""Host telemetry sampling and CSV audit logging for VigiLAN agents and servers.

Collects workstation CPU, memory, network throughput, established TCP
connections, visible top-level user applications (including active browser tab
titles), and mounted removable USB drives through ``psutil`` and Win32 APIs,
then persists each snapshot to CSV in client or server mode.

Implementation Notes:
    CPU Sampling:
        The first call to ``collect_system_metrics`` measures a 100 ms
        window so the initial record reflects actual load rather than
        0.0%. Subsequent calls are non-blocking.
    Network Throughput:
        Upload and download rates (kbps) are computed from
        ``time.monotonic()`` byte-counter deltas. The baseline call and
        intervals shorter than ``MIN_NET_SAMPLE_INTERVAL`` return 0.0 to
        avoid startup spikes; counter resets and detached NICs clamp to 0.0.
    Application Enumeration:
        On Windows, ``get_visible_user_apps`` enumerates visible top-level
        windows in Z-order via ``EnumWindows``, excludes shell hosts defined
        in ``WINDOWS_SHELL_EXCLUSIONS``, and extracts active tab titles for
        supported browsers in ``BROWSER_LABELS``. Non-Windows hosts fall back
        to RSS-ranked user-session processes.
    USB Auditing:
        ``get_connected_usb_drives`` inspects mounted partitions via ``psutil``
        and Win32 ``GetDriveTypeW`` / ``GetVolumeInformationW`` to report
        removable drives (``DRIVE_REMOVABLE``) with volume labels.
    CSV Persistence:
        ``append_telemetry_csv`` supports two modes when ``filepath`` is not
        explicitly provided: ``client`` writes locally to
        ``logs/lab_telemetry_log.csv`` and ``server`` writes per-client logs
        to ``logs/client/<client_id>_log.csv`` with sanitized filenames via
        ``get_client_log_path``. Writes are serialized under ``_csv_lock``,
        missing parent directories are created on demand, outdated schemas
        rotate to ``*_legacy.csv``, ``CSV_HEADERS`` is written once per new
        or empty file, and list fields are joined with ``; ``.
"""

from collections import defaultdict
import csv
import ctypes
from ctypes import wintypes
from datetime import datetime
import getpass
import os
import re
import sys
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

import psutil

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_LOG_PATH = os.path.join(BASE_DIR, "logs", "lab_telemetry_log.csv")
CLIENT_LOGS_DIR = os.path.join(BASE_DIR, "logs", "client")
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
    "usb_drives",
]

WINDOWS_SHELL_EXCLUSIONS = frozenset(
    {
        "textinputhost.exe",
        "shellexperiencehost.exe",
        "startmenuexperiencehost.exe",
        "searchhost.exe",
        "systemsettings.exe",
        "lockapp.exe",
        "widgets.exe",
        "widgetservice.exe",
        "runtimebroker.exe",
        "phoneexperiencehost.exe",
    }
)

FALLBACK_IGNORED_PROCESSES = frozenset(
    {
        "systemd",
        "kthreadd",
        "launchd",
        "idle",
    }
)

BROWSER_LABELS: Dict[str, Tuple[str, Tuple[str, ...]]] = {
    "msedge.exe": ("Edge", (" - Microsoft Edge",)),
    "chrome.exe": ("Chrome", (" - Google Chrome",)),
    "firefox.exe": ("Firefox", (" \u2014 Mozilla Firefox", " - Mozilla Firefox")),
    "brave.exe": ("Brave", (" - Brave",)),
    "opera.exe": ("Opera", (" - Opera",)),
    "vivaldi.exe": ("Vivaldi", (" - Vivaldi",)),
    "arc.exe": ("Arc", (" - Arc",)),
}

_metrics_lock = threading.Lock()
_csv_lock = threading.Lock()
_prev_net_counters: Optional[Tuple[float, int, int]] = None
_cpu_primed = False


def _format_window_label(proc_name: str, raw_title: str, max_title_len: int = 28) -> str:
    clean_title = raw_title.replace("\u200b", "").strip()
    proc_lower = proc_name.lower()

    if proc_lower in BROWSER_LABELS:
        short_browser, suffixes = BROWSER_LABELS[proc_lower]
        for suffix in suffixes:
            if clean_title.endswith(suffix):
                clean_title = clean_title[: -len(suffix)].strip()
                break
        if len(clean_title) > max_title_len:
            clean_title = clean_title[: max_title_len - 3].rstrip() + "..."
        return f"{short_browser}: {clean_title}" if clean_title else proc_name

    if proc_lower == "applicationframehost.exe":
        if len(clean_title) > max_title_len:
            clean_title = clean_title[: max_title_len - 3].rstrip() + "..."
        return f"{clean_title} (UWP)" if clean_title else proc_name

    return proc_name


def _collect_fallback_apps(limit: int = TOP_APPS_LIMIT) -> List[str]:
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
            if lower_name in FALLBACK_IGNORED_PROCESSES:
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


def get_visible_user_apps(limit: int = TOP_APPS_LIMIT) -> List[str]:
    if sys.platform != "win32":
        return _collect_fallback_apps(limit=limit)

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

        if proc_name.lower() in WINDOWS_SHELL_EXCLUSIONS:
            return True

        title_buf = ctypes.create_unicode_buffer(title_len + 1)
        user32.GetWindowTextW(hwnd, title_buf, title_len + 1)
        raw_title = title_buf.value

        if proc_name.lower() == "explorer.exe" and raw_title == "Program Manager":
            return True

        label = _format_window_label(proc_name, raw_title)
        if label not in visible_apps:
            visible_apps.append(label)
        return True

    user32.EnumWindows(WNDENUMPROC(enum_callback), 0)
    return visible_apps[:limit]


def get_connected_usb_drives() -> List[str]:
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

    seen_apps = get_visible_user_apps(limit=TOP_APPS_LIMIT)
    usb_drives = get_connected_usb_drives()

    return {
        "type": "TELEMETRY",
        "client_id": client_id,
        "cpu": cpu_pct,
        "ram": ram_pct,
        "up_kbps": up_kbps,
        "down_kbps": down_kbps,
        "established": established_count,
        "apps": seen_apps,
        "usb_drives": usb_drives,
    }


def get_client_log_path(
    client_id: str, base_dir: str = CLIENT_LOGS_DIR
) -> str:
    sanitized = re.sub(r"[^A-Za-z0-9._-]+", "_", str(client_id).strip()).strip("._")
    safe_name = sanitized or "UNKNOWN"
    return os.path.join(base_dir, f"{safe_name}_log.csv")


def append_telemetry_csv(
    telemetry: Dict[str, Any],
    filepath: Optional[str] = None,
    mode: str = "client",
) -> None:
    if filepath is None:
        if mode == "client":
            filepath = DEFAULT_LOG_PATH
        elif mode == "server":
            filepath = get_client_log_path(telemetry.get("client_id", "UNKNOWN"))
        else:
            raise ValueError(f"Unsupported CSV logging mode: {mode!r}")

    parent_dir = os.path.dirname(filepath)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    expected_header = ",".join(CSV_HEADERS)
    apps = telemetry.get("apps") or []
    usb_drives = telemetry.get("usb_drives") or []
    row = [
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        telemetry.get("client_id", "UNKNOWN"),
        telemetry.get("cpu", 0.0),
        telemetry.get("ram", 0.0),
        telemetry.get("up_kbps", 0.0),
        telemetry.get("down_kbps", 0.0),
        telemetry.get("established", 0),
        "; ".join(str(app) for app in apps),
        "; ".join(str(drive) for drive in usb_drives),
    ]

    with _csv_lock:
        if os.path.isfile(filepath) and os.path.getsize(filepath) > 0:
            with open(filepath, mode="r", encoding="utf-8") as check_file:
                first_line = check_file.readline().strip()
            if first_line != expected_header:
                root, ext = os.path.splitext(filepath)
                legacy_path = f"{root}_legacy{ext or '.csv'}"
                if os.path.exists(legacy_path):
                    os.remove(legacy_path)
                os.rename(filepath, legacy_path)

        needs_header = not os.path.isfile(filepath) or os.path.getsize(filepath) == 0
        with open(filepath, mode="a", newline="", encoding="utf-8") as csv_file:
            writer = csv.writer(csv_file)
            if needs_header:
                writer.writerow(CSV_HEADERS)
            writer.writerow(row)

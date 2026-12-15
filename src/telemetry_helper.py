"""Host telemetry sampling and CSV audit logging for VigiLAN agents.

Collects workstation CPU, memory, network throughput, established TCP
connections, and top user-space applications through ``psutil``, then
persists each snapshot to ``logs/lab_telemetry_log.csv``.

Implementation Notes:
    CPU Sampling:
        The first call to ``collect_system_metrics`` measures a 100 ms
        window so the initial record reflects actual load rather than
        0.0%. Subsequent calls are non-blocking.
    Network Throughput:
        Upload and download rates (kbps) are computed from
        ``time.monotonic()`` byte-counter deltas. The baseline call and
        intervals shorter than ``MIN_NET_SAMPLE_INTERVAL`` return 0.0 to
        avoid startup spikes; counter resets clamp to 0.0.
    Process Ranking:
        ``_collect_top_apps`` restricts enumeration to the active user
        session, excludes OS shell hosts and system daemons defined in
        ``IGNORED_PROCESSES``, and aggregates RSS memory by lowercase
        executable name so multi-process applications rank accurately.
    CSV Persistence:
        ``append_telemetry_csv`` guards writes with ``_csv_lock``,
        creates missing parent directories, writes ``CSV_HEADERS`` only
        for new or empty files, and formats ``active_apps`` as a
        semicolon-delimited string.
"""

from collections import defaultdict
import csv
import getpass
import os
import threading
import time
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

IGNORED_PROCESSES = frozenset(
    {
        "system idle process",
        "system",
        "registry",
        "memcompression",
        "memory compression",
        "smss.exe",
        "csrss.exe",
        "wininit.exe",
        "winlogon.exe",
        "services.exe",
        "lsass.exe",
        "lsaiso.exe",
        "svchost.exe",
        "fontdrvhost.exe",
        "dwm.exe",
        "sihost.exe",
        "taskhostw.exe",
        "ctfmon.exe",
        "conhost.exe",
        "openconsole.exe",
        "dllhost.exe",
        "spoolsv.exe",
        "audiodg.exe",
        "wmiprvse.exe",
        "wudfhost.exe",
        "dashost.exe",
        "explorer.exe",
        "runtimebroker.exe",
        "applicationframehost.exe",
        "systemsettingsbroker.exe",
        "searchhost.exe",
        "searchindexer.exe",
        "searchapp.exe",
        "startmenuexperiencehost.exe",
        "shellexperiencehost.exe",
        "textinputhost.exe",
        "backgroundtaskhost.exe",
        "widgets.exe",
        "widgetservice.exe",
        "phoneexperiencehost.exe",
        "lockapp.exe",
        "securityhealthservice.exe",
        "securityhealthsystray.exe",
        "msmpeng.exe",
        "nissrv.exe",
        "mpdefendercoreservice.exe",
        "smartscreen.exe",
        "msedgewebview2.exe",
        "trustedinstaller.exe",
        "tiworker.exe",
        "systemd",
        "kthreadd",
        "launchd",
    }
)

_metrics_lock = threading.Lock()
_csv_lock = threading.Lock()
_prev_net_counters: Optional[Tuple[float, int, int]] = None
_cpu_primed = False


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

    top_apps = _collect_top_apps(TOP_APPS_LIMIT)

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
    parent_dir = os.path.dirname(filepath)
    if parent_dir:
        os.makedirs(parent_dir, exist_ok=True)

    apps = telemetry.get("apps") or []
    row = [
        datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        telemetry.get("client_id", "UNKNOWN"),
        telemetry.get("cpu", 0.0),
        telemetry.get("ram", 0.0),
        telemetry.get("up_kbps", 0.0),
        telemetry.get("down_kbps", 0.0),
        telemetry.get("established", 0),
        "; ".join(str(app) for app in apps),
    ]

    with _csv_lock:
        needs_header = not os.path.isfile(filepath) or os.path.getsize(filepath) == 0
        with open(filepath, mode="a", newline="", encoding="utf-8") as csv_file:
            writer = csv.writer(csv_file)
            if needs_header:
                writer.writerow(CSV_HEADERS)
            writer.writerow(row)

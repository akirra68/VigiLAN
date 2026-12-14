"""
telemetry_helper.py — VigiLAN Host System Metrics Collector & CSV Audit Logger.

Extracts real-time CPU, memory, network throughput, active TCP socket count,
and running user-space processes using `psutil`, and persists records to CSV.
"""

import csv
import os
import time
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

# State cache for calculating delta network throughput (kbps)
_prev_net_counters: Tuple[float, int, int] = (
    time.time(),
    psutil.net_io_counters().bytes_sent,
    psutil.net_io_counters().bytes_recv,
)


def collect_system_metrics(client_id: str) -> Dict[str, Any]:
    """Sample current workstation performance metrics and return a telemetry dict.

    TODO (Module Owner - Telemetry & Data Logging):
    1. Refine `top_apps` filtering to exclude background Windows/system daemons
       and return the top 5 user-facing applications sorted by memory/CPU usage.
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

    # 4. Collect running process names safely (handling SYSTEM AccessDenied)
    # TODO: Enhance filtering/sorting of active user applications
    seen_apps: List[str] = []
    for proc in psutil.process_iter(["name"]):
        try:
            proc_name = proc.info.get("name")
            if proc_name and proc_name not in seen_apps:
                seen_apps.append(proc_name)
            if len(seen_apps) >= 5:
                break
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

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

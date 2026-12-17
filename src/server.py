"""
server.py — Central VigiLAN Multithreaded Monitoring Server.

Manages concurrent TCP control channels (node registration, USB insertion events,
and alert dispatch), a connectionless UDP telemetry listener, an automated
heartbeat watchdog thread, and an auto-refreshing CLI management console.
"""

import ctypes
import json
import os
import socket
import sys
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Deque, Dict, List, Tuple

if sys.platform == "win32":
    import msvcrt

from protocol import (
    TCP_PORT,
    UDP_PORT,
    UDP_BUFFER_SIZE,
    WATCHDOG_CHECK_INTERVAL,
    WATCHDOG_TIMEOUT,
    recv_tcp_json,
    send_tcp_json,
)
from telemetry_helper import append_telemetry_csv

HOST_BIND = "0.0.0.0"
AUTO_REFRESH_INTERVAL = 2.0
TABLE_WIDTH = 126
APPS_COL_INDENT = 88
MAX_TERMINAL_APPS = 5
RESOURCE_WARN_THRESHOLD = 85.0

ANSI_RESET = "\033[0m"
ANSI_GREEN = "\033[92m"
ANSI_RED = "\033[91m"
ANSI_RED_BOLD = "\033[1;91m"
ANSI_YELLOW_BOLD = "\033[1;93m"


def _init_windows_vt() -> bool:
    """Enable Windows Virtual Terminal Processing for ANSI color output."""
    if sys.platform != "win32":
        return True
    try:
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            return bool(os.environ.get("WT_SESSION") or os.environ.get("TERM_PROGRAM"))
        # ENABLE_VIRTUAL_TERMINAL_PROCESSING = 0x0004
        return bool(kernel32.SetConsoleMode(handle, mode.value | 0x0004))
    except Exception:
        return False


_VT_ENABLED = _init_windows_vt()

# Shared state registry protected by `registry_lock`
clients_registry: Dict[str, Dict[str, Any]] = {}
security_events: Deque[str] = deque(maxlen=3)
registry_lock = threading.Lock()
shutdown_event = threading.Event()


def handle_tcp_client(conn: socket.socket, addr: tuple) -> None:
    """Handle persistent TCP control session for a single registered workstation."""
    registered_id = None
    try:
        initial_msg = recv_tcp_json(conn)
        if not initial_msg or initial_msg.get("type") != "REGISTER":
            return

        registered_id = initial_msg.get("client_id", f"NODE-{addr[0]}")
        with registry_lock:
            clients_registry[registered_id] = {
                "client_id": registered_id,
                "ip": addr[0],
                "mac": initial_msg.get("mac", "N/A"),
                "os": initial_msg.get("os", "Unknown"),
                "status": "ONLINE",
                "last_seen": time.time(),
                "tcp_conn": conn,
                "cpu": 0.0,
                "ram": 0.0,
                "up_kbps": 0.0,
                "down_kbps": 0.0,
                "established": 0,
                "apps": [],
                "usb_drives": [],
            }

        send_tcp_json(
            conn,
            {"type": "ACK", "message": f"Registered {registered_id} on VigiLAN Server"},
        )

        # Keep TCP socket open to detect disconnect or receive USB security events
        while not shutdown_event.is_set():
            data = recv_tcp_json(conn)
            if data is None:
                break

            if data.get("type") == "USB_EVENT":
                drives = data.get("drives", [])
                ts = datetime.now().strftime("%H:%M:%S")
                if drives:
                    with registry_lock:
                        security_events.append(
                            f"[{ts}] {registered_id} ({addr[0]}) plugged in: {', '.join(drives)}"
                        )
                        if registered_id in clients_registry:
                            existing = clients_registry[registered_id].get("usb_drives", [])
                            merged = list(dict.fromkeys(existing + drives))
                            clients_registry[registered_id]["usb_drives"] = merged
    except (ConnectionResetError, OSError, ValueError):
        pass
    finally:
        if registered_id:
            with registry_lock:
                if registered_id in clients_registry:
                    clients_registry[registered_id]["status"] = "OFFLINE (DISC)"
                    clients_registry[registered_id]["tcp_conn"] = None
        conn.close()


def tcp_listener_loop() -> None:
    """Accept incoming TCP registration connections concurrently."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as tcp_sock:
        tcp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        tcp_sock.bind((HOST_BIND, TCP_PORT))
        tcp_sock.listen(32)
        tcp_sock.settimeout(1.0)

        while not shutdown_event.is_set():
            try:
                conn, addr = tcp_sock.accept()
                worker = threading.Thread(
                    target=handle_tcp_client, args=(conn, addr), daemon=True
                )
                worker.start()
            except socket.timeout:
                continue


def udp_telemetry_loop() -> None:
    """Receive high-frequency UDP telemetry datagrams and update node state."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp_sock:
        udp_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        udp_sock.bind((HOST_BIND, UDP_PORT))
        udp_sock.settimeout(1.0)

        while not shutdown_event.is_set():
            try:
                raw_data, addr = udp_sock.recvfrom(UDP_BUFFER_SIZE)
                payload = json.loads(raw_data.decode("utf-8"))
                if payload.get("type") != "TELEMETRY":
                    continue

                cid = payload.get("client_id")
                if not cid:
                    continue

                with registry_lock:
                    if cid not in clients_registry:
                        clients_registry[cid] = {
                            "client_id": cid,
                            "ip": addr[0],
                            "mac": "UNREGISTERED",
                            "os": "Unknown",
                            "tcp_conn": None,
                        }
                    entry = clients_registry[cid]
                    entry["ip"] = addr[0]
                    entry["status"] = "ONLINE"
                    entry["last_seen"] = time.time()
                    entry["cpu"] = payload.get("cpu", 0.0)
                    entry["ram"] = payload.get("ram", 0.0)
                    entry["up_kbps"] = payload.get("up_kbps", 0.0)
                    entry["down_kbps"] = payload.get("down_kbps", 0.0)
                    entry["established"] = payload.get("established", 0)
                    entry["apps"] = payload.get("apps", [])
                    entry["usb_drives"] = payload.get("usb_drives", [])

                try:
                    append_telemetry_csv(payload, mode="server")
                except OSError:
                    pass
            except (socket.timeout, json.JSONDecodeError, UnicodeDecodeError):
                continue


def watchdog_loop() -> None:
    """Mark nodes as OFFLINE (TIMEOUT) if UDP heartbeats exceed WATCHDOG_TIMEOUT."""
    while not shutdown_event.is_set():
        now = time.time()
        with registry_lock:
            for node in clients_registry.values():
                if (
                    node.get("status") == "ONLINE"
                    and (now - node.get("last_seen", 0)) > WATCHDOG_TIMEOUT
                ):
                    node["status"] = "OFFLINE (TIMEOUT)"
        time.sleep(WATCHDOG_CHECK_INTERVAL)


def dispatch_alert(message: str, target_id: str = "ALL") -> int:
    """Send a framed TCP ALERT message to a specific node or broadcast to all."""
    sent_count = 0
    alert_packet = {"type": "ALERT", "message": message}

    with registry_lock:
        targets = (
            list(clients_registry.values())
            if target_id.upper() == "ALL"
            else [clients_registry[target_id]]
            if target_id in clients_registry
            else []
        )

        for node in targets:
            tcp_conn = node.get("tcp_conn")
            if tcp_conn is not None:
                try:
                    send_tcp_json(tcp_conn, alert_packet)
                    sent_count += 1
                except OSError:
                    node["tcp_conn"] = None
                    node["status"] = "OFFLINE (ERROR)"

    return sent_count


def _format_right_cell(label: str) -> str:
    """Ensure a single app or USB label fits cleanly within the right column."""
    max_width = TABLE_WIDTH - APPS_COL_INDENT
    if len(label) > max_width:
        return label[: max_width - 3].rstrip() + "..."
    return label


def _color_enabled() -> bool:
    """Return True when stdout is an interactive terminal that supports ANSI colors."""
    return _VT_ENABLED and not os.environ.get("NO_COLOR") and sys.stdout.isatty()


def _style(text: str, ansi_code: str, use_color: bool) -> str:
    """Wrap pre-padded text in ANSI escape codes when terminal colors are active."""
    if not use_color:
        return text
    return f"{ansi_code}{text}{ANSI_RESET}"


def _format_metric_cell(
    value: float, threshold: float = RESOURCE_WARN_THRESHOLD
) -> Tuple[str, bool]:
    """Format a CPU/RAM percentage into a 7-char cell with '!' if over threshold."""
    exceeded = value > threshold
    marker = "!" if exceeded else " "
    return f"{value:>5.1f}%{marker}", exceeded


def _build_load_warning(
    cpu: float, ram: float, threshold: float = RESOURCE_WARN_THRESHOLD
) -> str:
    """Build a visual warning badge when CPU or RAM exceeds the threshold."""
    breached: List[str] = []
    limit_int = int(threshold)
    if cpu > threshold:
        breached.append(f"CPU >{limit_int}%")
    if ram > threshold:
        breached.append(f"RAM >{limit_int}%")
    if not breached:
        return ""
    return f"[!] HIGH LOAD: {', '.join(breached)}"


def _compute_fleet_summary(
    nodes: List[Tuple[str, Dict[str, Any]]],
    threshold: float = RESOURCE_WARN_THRESHOLD,
) -> Dict[str, int]:
    """Compute aggregate online, offline, and high-load counts across all nodes."""
    total = len(nodes)
    online = 0
    high_load = 0
    for _, info in nodes:
        if info.get("status") == "ONLINE":
            online += 1
            cpu = float(info.get("cpu") or 0.0)
            ram = float(info.get("ram") or 0.0)
            if cpu > threshold or ram > threshold:
                high_load += 1
    return {
        "total": total,
        "online": online,
        "offline": total - online,
        "high_load": high_load,
    }


def render_dashboard() -> None:
    """Render a compact, auto-refreshing CLI telemetry table with summary & alerts."""
    os.system("cls" if os.name == "nt" else "clear")
    now_dt = datetime.now()
    now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    now_epoch = time.time()
    use_color = _color_enabled()
    threshold_int = int(RESOURCE_WARN_THRESHOLD)

    with registry_lock:
        sorted_nodes = [
            (
                cid,
                {
                    **info,
                    "apps": list(info.get("apps") or []),
                    "usb_drives": list(info.get("usb_drives") or []),
                },
            )
            for cid, info in sorted(clients_registry.items())
        ]
        recent_usb = list(security_events)

    summary = _compute_fleet_summary(sorted_nodes)
    online_label = _style(f"ONLINE: {summary['online']}", ANSI_GREEN, use_color)
    offline_label = (
        _style(f"OFFLINE: {summary['offline']}", ANSI_RED, use_color)
        if summary["offline"] > 0
        else f"OFFLINE: {summary['offline']}"
    )
    high_load_text = f"High Load (>{threshold_int}%): {summary['high_load']}"
    if summary["high_load"] > 0:
        high_load_label = _style(f"{high_load_text} [!]", ANSI_RED_BOLD, use_color)
    else:
        high_load_label = high_load_text
    usb_count_text = f"USB Alerts: {len(recent_usb)}"
    usb_label = (
        _style(usb_count_text, ANSI_YELLOW_BOLD, use_color)
        if recent_usb
        else usb_count_text
    )

    print("=" * TABLE_WIDTH)
    print(
        f"  VigiLAN CENTRAL MONITOR  |  TCP:{TCP_PORT} UDP:{UDP_PORT}  |  "
        f"Snapshot: {now_str} (Auto-Refresh {int(AUTO_REFRESH_INTERVAL)}s)"
    )
    print(
        f"  Nodes: {summary['total']} Total  |  {online_label}  |  "
        f"{offline_label}  |  {high_load_label}  |  {usb_label}"
    )
    print("=" * TABLE_WIDTH)
    header = (
        f"{'NODE ID':<12} {'IP ADDRESS':<15} {'STATUS':<17} "
        f"{'CPU% ':>7} {'RAM% ':>7} {'TCP':>4} {'UP/DN (kbps)':>14} {'AGE':>4} "
        f"{'ACTIVE APPS'}"
    )
    print(header)
    print("-" * TABLE_WIDTH)

    if not sorted_nodes:
        print("  [Waiting for workstation agents to register...]")
    else:
        for idx, (cid, info) in enumerate(sorted_nodes):
            status_raw = str(info.get("status", "-"))
            is_online = status_raw == "ONLINE"
            status_padded = f"{status_raw:<17}"
            if is_online:
                status_cell = _style(status_padded, ANSI_GREEN, use_color)
            elif status_raw.startswith("OFFLINE"):
                status_cell = _style(status_padded, ANSI_RED, use_color)
            else:
                status_cell = status_padded

            cpu_val = float(info.get("cpu") or 0.0)
            ram_val = float(info.get("ram") or 0.0)
            if is_online:
                cpu_plain, cpu_warn = _format_metric_cell(cpu_val)
                ram_plain, ram_warn = _format_metric_cell(ram_val)
                warn_badge = _build_load_warning(cpu_val, ram_val)
            else:
                cpu_plain, cpu_warn = f"{cpu_val:>5.1f}% ", False
                ram_plain, ram_warn = f"{ram_val:>5.1f}% ", False
                warn_badge = ""
            cpu_cell = _style(cpu_plain, ANSI_RED_BOLD, use_color) if cpu_warn else cpu_plain
            ram_cell = _style(ram_plain, ANSI_RED_BOLD, use_color) if ram_warn else ram_plain

            net_str = f"{info.get('up_kbps', 0):.1f}/{info.get('down_kbps', 0):.1f}"
            age_sec = max(int(now_epoch - info.get("last_seen", now_epoch)), 0)
            age_str = f"{age_sec}s"
            tcp_est = info.get("established", 0)
            mac_label = f"MAC: {info.get('mac', 'N/A')}"

            # Place attached removable USB drives first so they are immediately visible
            usb_items = [f"[{u}]" for u in info.get("usb_drives", [])]
            app_items = info.get("apps", [])[:MAX_TERMINAL_APPS]
            right_items: List[str] = usb_items + app_items

            first_right = _format_right_cell(right_items[0]) if right_items else "-"
            second_right = _format_right_cell(right_items[1]) if len(right_items) > 1 else ""

            # Row 1: Primary node telemetry + first USB/app item
            print(
                f"{cid:<12} {info.get('ip', '-'):<15} {status_cell} "
                f"{cpu_cell} {ram_cell} "
                f"{tcp_est:>4} {net_str:>14} {age_str:>4} {first_right}"
            )

            # Row 2: MAC address + threshold warning badge on left, second item on right
            if warn_badge:
                left_plain_len = len(mac_label) + 2 + len(warn_badge)
                pad = " " * max(APPS_COL_INDENT - left_plain_len, 1)
                badge_styled = _style(warn_badge, ANSI_RED_BOLD, use_color)
                print(f"{mac_label}  {badge_styled}{pad}{second_right}")
            else:
                print(f"{mac_label:<{APPS_COL_INDENT}}{second_right}")

            # Row 3+: Remaining active apps vertically (1 item per row)
            for extra_item in right_items[2:]:
                print(f"{' ' * APPS_COL_INDENT}{_format_right_cell(extra_item)}")

            if idx < len(sorted_nodes) - 1:
                print("-" * TABLE_WIDTH)

    print("=" * TABLE_WIDTH)
    if recent_usb:
        print(_style("  [USB SECURITY LOG]", ANSI_YELLOW_BOLD, use_color))
        for ev in recent_usb:
            print(f"   * {ev}")
        print("-" * TABLE_WIDTH)

    print(f"Legend  : [!] CPU/RAM exceeds {threshold_int}% threshold")
    print("Commands: [1] Broadcast Alert | [2] Unicast Alert | [0] Exit")


def _wait_for_command(timeout: float) -> str:
    """Wait up to `timeout` seconds for a single keypress without blocking refresh."""
    if sys.platform == "win32":
        deadline = time.time() + timeout
        while time.time() < deadline and not shutdown_event.is_set():
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                if ch in ("\x00", "\xe0"):
                    if msvcrt.kbhit():
                        msvcrt.getwch()
                    continue
                return ch
            time.sleep(0.1)
        return ""

    try:
        return input().strip()
    except (EOFError, KeyboardInterrupt):
        return "0"


def cli_control_loop() -> None:
    """Auto-refreshing operator console for monitoring and dispatching alerts."""
    while not shutdown_event.is_set():
        render_dashboard()
        print("\nPress [1], [2], or [0] > ", end="", flush=True)
        choice = _wait_for_command(AUTO_REFRESH_INTERVAL)

        if choice == "1":
            print("1")
            msg = input("Broadcast alert message: ").strip()
            if msg:
                count = dispatch_alert(msg, target_id="ALL")
                print(f"[OK] Broadcast delivered to {count} active node(s).")
                time.sleep(1.2)
        elif choice == "2":
            print("2")
            target = input("Target Node ID (e.g., NODE-01): ").strip()
            msg = input(f"Alert message for {target}: ").strip()
            if target and msg:
                count = dispatch_alert(msg, target_id=target)
                if count:
                    print(f"[OK] Unicast alert delivered to {target}.")
                else:
                    print(f"[WARN] Node '{target}' is offline or not registered.")
                time.sleep(1.2)
        elif choice == "0":
            print("0\nShutting down VigiLAN Server...")
            shutdown_event.set()
            break


def main() -> None:
    threads = [
        threading.Thread(target=tcp_listener_loop, name="TCP-Listener", daemon=True),
        threading.Thread(target=udp_telemetry_loop, name="UDP-Listener", daemon=True),
        threading.Thread(target=watchdog_loop, name="Watchdog-Monitor", daemon=True),
    ]
    for t in threads:
        t.start()

    cli_control_loop()


if __name__ == "__main__":
    main()
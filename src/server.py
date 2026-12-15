"""
server.py — Central VigiLAN Multithreaded Monitoring Server.

Manages concurrent TCP control channels (node registration & alert dispatch),
a connectionless UDP telemetry listener, an automated heartbeat watchdog thread,
and an auto-refreshing CLI management console.
"""

import json
import os
import socket
import sys
import threading
import time
from datetime import datetime
from typing import Any, Dict, List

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

HOST_BIND = "0.0.0.0"
AUTO_REFRESH_INTERVAL = 2.0
TABLE_WIDTH = 116
APPS_COL_INDENT = 82
MAX_TERMINAL_APPS = 5

# Shared state registry protected by `registry_lock`
clients_registry: Dict[str, Dict[str, Any]] = {}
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
            }

        send_tcp_json(
            conn,
            {"type": "ACK", "message": f"Registered {registered_id} on VigiLAN Server"},
        )

        # Keep TCP socket open to detect disconnect or receive future client control frames
        while not shutdown_event.is_set():
            data = recv_tcp_json(conn)
            if data is None:
                break
    except (ConnectionResetError, OSError, ValueError):
        pass
    finally:
        if registered_id:
            with registry_lock:
                if registered_id in clients_registry:
                    clients_registry[registered_id]["status"] = "OFFLINE (DISCONNECTED)"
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


def _format_app_cell(app_label: str) -> str:
    """Ensure a single app label fits cleanly within the ACTIVE APPS column width."""
    max_width = TABLE_WIDTH - APPS_COL_INDENT
    if len(app_label) > max_width:
        return app_label[: max_width - 3].rstrip() + "..."
    return app_label


def render_dashboard() -> None:
    """Render a formatted CLI telemetry table with 1 active app per row.

    TODO (Module Owner - Server UI & QA):
    - Add summary counters in the header/footer (e.g. Total Online vs Offline nodes).
    - Add visual status indicators or highlight rows when CPU/RAM exceeds 85%.
    """
    os.system("cls" if os.name == "nt" else "clear")
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print("=" * TABLE_WIDTH)
    print(
        f"  VigiLAN CENTRAL MONITOR  |  TCP:{TCP_PORT} UDP:{UDP_PORT}  |  "
        f"Snapshot: {now_str} (Auto-Refresh {int(AUTO_REFRESH_INTERVAL)}s)"
    )
    print("=" * TABLE_WIDTH)
    header = (
        f"{'NODE ID':<12} {'IP ADDRESS':<15} {'STATUS':<22} "
        f"{'CPU%':>6} {'RAM%':>6} {'UP/DN (kbps)':>15} {'ACTIVE APPS'}"
    )
    print(header)
    print("-" * TABLE_WIDTH)

    with registry_lock:
        if not clients_registry:
            print("  [Waiting for workstation agents to register...]")
        else:
            sorted_nodes = sorted(clients_registry.items())
            for idx, (cid, info) in enumerate(sorted_nodes):
                net_str = f"{info.get('up_kbps', 0):.1f}/{info.get('down_kbps', 0):.1f}"
                apps: List[str] = info.get("apps", [])[:MAX_TERMINAL_APPS]
                first_app = _format_app_cell(apps[0]) if apps else "-"

                print(
                    f"{cid:<12} {info.get('ip', '-'):<15} {info.get('status', '-'):<22} "
                    f"{info.get('cpu', 0):>5.1f}% {info.get('ram', 0):>5.1f}% "
                    f"{net_str:>15} {first_app}"
                )

                # Print remaining active apps vertically (1 app per row) aligned under ACTIVE APPS
                for extra_app in apps[1:]:
                    print(f"{' ' * APPS_COL_INDENT}{_format_app_cell(extra_app)}")

                if idx < len(sorted_nodes) - 1:
                    print("-" * TABLE_WIDTH)

    print("=" * TABLE_WIDTH)
    print("Commands: [1] Broadcast Alert | [2] Unicast Alert | [0] Exit")


def _wait_for_command(timeout: float) -> str:
    """Wait up to `timeout` seconds for a single keypress without blocking refresh."""
    if sys.platform == "win32":
        deadline = time.time() + timeout
        while time.time() < deadline and not shutdown_event.is_set():
            if msvcrt.kbhit():
                ch = msvcrt.getwch()
                # Ignore extended function/arrow key prefixes
                if ch in ("\x00", "\xe0"):
                    if msvcrt.kbhit():
                        msvcrt.getwch()
                    continue
                return ch
            time.sleep(0.1)
        return ""

    # Fallback for Linux/macOS terminals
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
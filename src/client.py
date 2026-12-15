"""
client.py — VigiLAN Managed Workstation Telemetry & Alert Agent.

Establishes a persistent TCP control channel with the central server for node
registration, instant USB insertion security events, and real-time administrative
alert reception (with native Windows top-most pop-up notifications), while
streaming host resource telemetry over UDP every 3 seconds.
"""

import argparse
import ctypes
import json
import os
import platform
import socket
import sys
import threading
import time

if sys.platform == "win32":
    import winsound

from protocol import (
    TCP_PORT,
    TELEMETRY_INTERVAL,
    UDP_PORT,
    get_mac_address,
    recv_tcp_json,
    send_tcp_json,
)
from telemetry_helper import append_telemetry_csv, collect_system_metrics

# Guard standard streams when launched headless via pythonw.exe on Windows
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")

stop_event = threading.Event()
tcp_send_lock = threading.Lock()


def show_desktop_alert(message: str) -> None:
    """Display a non-blocking, always-on-top native Windows alert dialog."""

    def _popup_worker() -> None:
        print("\n" + "!" * 65)
        print(f"  [SERVER ALERT] {message}")
        print("!" * 65 + "\n")

        if sys.platform == "win32":
            try:
                winsound.MessageBeep(winsound.MB_ICONEXCLAMATION)
                # 0x30 (MB_ICONWARNING) | 0x40000 (MB_TOPMOST) | 0x1000 (MB_SYSTEMMODAL)
                flags = 0x00000030 | 0x00040000 | 0x00001000
                ctypes.windll.user32.MessageBoxW(
                    0,
                    message,
                    "VigiLAN — Peringatan Laboratorium",
                    flags,
                )
            except Exception:
                pass

    threading.Thread(target=_popup_worker, daemon=True).start()


def tcp_alert_listener(tcp_sock: socket.socket) -> None:
    """Listen asynchronously for framed TCP ALERT messages from the server."""
    while not stop_event.is_set():
        try:
            msg = recv_tcp_json(tcp_sock)
            if msg is None:
                print("\n[DISCONNECTED] Server closed the TCP control channel.")
                stop_event.set()
                break
            if msg.get("type") == "ALERT":
                show_desktop_alert(msg.get("message", ""))
        except (ConnectionResetError, OSError, ValueError):
            if not stop_event.is_set():
                print("\n[ERROR] Lost TCP connection to monitoring server.")
                stop_event.set()
            break


def udp_telemetry_sender(
    tcp_sock: socket.socket, server_ip: str, client_id: str, log_csv: bool
) -> None:
    """Periodically sample local host metrics and transmit via UDP datagrams."""
    prev_usb_set = set()

    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as udp_sock:
        while not stop_event.is_set():
            metrics = collect_system_metrics(client_id)
            raw_payload = json.dumps(metrics).encode("utf-8")

            # Notify server immediately via reliable TCP if a new USB drive is plugged in
            current_usb_set = set(metrics.get("usb_drives", []))
            newly_inserted = sorted(current_usb_set - prev_usb_set)
            if newly_inserted:
                print(f"[USB DETECTED] Newly mounted removable drive(s): {', '.join(newly_inserted)}")
                try:
                    with tcp_send_lock:
                        send_tcp_json(
                            tcp_sock,
                            {
                                "type": "USB_EVENT",
                                "client_id": client_id,
                                "drives": newly_inserted,
                            },
                        )
                except OSError:
                    pass
            prev_usb_set = current_usb_set

            try:
                udp_sock.sendto(raw_payload, (server_ip, UDP_PORT))
                if log_csv:
                    append_telemetry_csv(metrics)
            except OSError as exc:
                print(f"[UDP WARN] Failed to transmit telemetry packet: {exc}")

            stop_event.wait(TELEMETRY_INTERVAL)


def run_agent(server_ip: str, client_id: str, log_csv: bool = True) -> None:
    """Connect to the VigiLAN server, register node metadata, and start workers."""
    os_info = f"{platform.system()} {platform.release()}"
    mac_addr = get_mac_address()

    tcp_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        print(f"[INFO] Connecting to VigiLAN Server at {server_ip}:{TCP_PORT}...")
        tcp_sock.connect((server_ip, TCP_PORT))

        register_payload = {
            "type": "REGISTER",
            "client_id": client_id,
            "mac": mac_addr,
            "os": os_info,
        }
        with tcp_send_lock:
            send_tcp_json(tcp_sock, register_payload)

        ack = recv_tcp_json(tcp_sock)
        if not ack or ack.get("type") != "ACK":
            print("[ERROR] Server did not acknowledge registration.")
            return

        print(f"[CONNECTED] {ack.get('message')} (ID={client_id}, MAC={mac_addr})")

        listener_thread = threading.Thread(
            target=tcp_alert_listener, args=(tcp_sock,), daemon=True
        )
        telemetry_thread = threading.Thread(
            target=udp_telemetry_sender,
            args=(tcp_sock, server_ip, client_id, log_csv),
            daemon=True,
        )

        listener_thread.start()
        telemetry_thread.start()

        while not stop_event.is_set():
            time.sleep(0.5)

    except KeyboardInterrupt:
        print("\n[INFO] Shutting down workstation agent...")
        stop_event.set()
    except OSError as exc:
        print(f"[CONNECTION FAILED] Could not reach {server_ip}:{TCP_PORT} -> {exc}")
    finally:
        tcp_sock.close()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="VigiLAN Managed Workstation Telemetry Agent"
    )
    parser.add_argument(
        "--server",
        default="192.168.10.1",
        help="IPv4 address of the VigiLAN central server (default: 192.168.10.1)",
    )
    parser.add_argument(
        "--id",
        default=socket.gethostname(),
        help="Unique workstation identifier (default: local hostname)",
    )
    parser.add_argument(
        "--no-csv",
        action="store_true",
        help="Disable local CSV telemetry audit logging",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    run_agent(server_ip=args.server, client_id=args.id, log_csv=not args.no_csv)
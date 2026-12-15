# VigiLAN — Lightweight Dual-Protocol LAN Telemetry & Node Monitoring System

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Protocol](https://img.shields.io/badge/Transport-Raw%20TCP%20%2B%20UDP-008080)](#wire-protocol-specification)
[![Dependency](https://img.shields.io/badge/psutil-7.2.2%2B-4B8BBE)](https://pypi.org/project/psutil/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**VigiLAN** is a lightweight, zero-broker client-server telemetry and workstation monitoring system engineered for air-gapped or local area networks (LAN). Built directly on raw POSIX/Winsock-compatible `socket` primitives in Python, VigiLAN combines reliable length-prefixed **TCP** control channels with low-latency **UDP** metric streaming to provide real-time fleet visibility, fault-tolerant heartbeat tracking, and instant administrative alerting without requiring internet connectivity.

---

## Key Capabilities

* **Hybrid Dual-Protocol Transport:**
  * **TCP (Port `5050`):** Connection-oriented control plane for node registration (`REGISTER` / `ACK`) and administrative command/alert dispatch (`ALERT` in both unicast and broadcast modes).
  * **UDP (Port `5051`):** Connectionless data plane streaming real-time host telemetry (`TELEMETRY`) every 3 seconds with minimal framing overhead.
* **Deterministic TCP Stream Framing:** Implements a 4-byte Big-Endian (`!I`) length-prefix header over TCP streams to eliminate packet fragmentation and sticky-packet boundary issues.
* **Autonomous Watchdog Fault Detection:** Background server monitor thread continuously evaluates node heartbeat timestamps and transitions unresponsive workstations to `OFFLINE (TIMEOUT)` after a 10-second threshold.
* **Active GUI & System Inspection:** Captures CPU utilisation, memory consumption, network interface throughput (kbps), active TCP socket count, and foreground user applications via `psutil` and Win32 window enumeration, with structured CSV audit logging.
* **Switchless Virtual-Star Ready:** Supports both multi-subnet direct interface binding (`0.0.0.0`) and Layer-2 OS bridging for direct workstation-to-server deployments without requiring a dedicated hardware switch.

---

## System Architecture

```text
+-----------------------------------+                       +-----------------------------------+
|         Managed Workstation       |                       |         Central Monitor           |
|          (src/client.py)          |                       |          (src/server.py)          |
|                                   |                       |                                   |
|  +-----------------------------+  |   TCP :5050 (Framed)  |  +-----------------------------+  |
|  | Registration & Alert Client |<========================>|  | TCP Control & Alert Handler |  |
|  +-----------------------------+  |   REGISTER / ACK /    |  +-----------------------------+  |
|                                   |   ALERT (Unicast/All) |                 |                 |
|  +-----------------------------+  |                       |                 v                 |
|  |   Telemetry Collector       |  |   UDP :5051 (3s tick) |  +-----------------------------+  |
|  | (src/telemetry_helper.py)   |------------------------->|  | UDP Receiver & Node State   |  |
|  +-----------------------------+  |   JSON Metric Payload |  | Table + 10s Watchdog Thread |  |
|                 |                 |                       |  +-----------------------------+  |
|                 v                 |                       |                 |                 |
|     [logs/lab_telemetry_log.csv]  |                       |    [Live Auto-Refresh TUI]      |
+-----------------------------------+                       +-----------------------------------+
```

---

## Repository Structure

```text
VigiLAN/
├── src/
│   ├── protocol.py           # Wire protocol constants, 4-byte TCP framing, and MAC utilities
│   ├── server.py             # Multithreaded TCP/UDP listener, watchdog monitor, and auto-refresh CLI
│   ├── client.py             # Node registration agent, UDP telemetry emitter, and alert listener
│   └── telemetry_helper.py   # Host resource sampler, foreground GUI detector, and CSV audit writer
├── docs/
│   └── DEPLOYMENT.md         # Physical LAN topologies, Dual-Subnet vs. L2 Bridge & Firewall guide
├── logs/
│   └── .gitkeep              # Directory for local CSV telemetry audit logs
├── requirements.txt          # Python package dependencies
├── .gitignore                # Excludes bytecode, virtual environments, PCAP captures, and CSV logs
└── LICENSE                   # MIT License
```

---

## Wire Protocol Specification

All control and telemetry payloads are UTF-8 encoded JSON objects. TCP payloads are preceded by an unsigned 32-bit network-byte-order integer (`struct.pack("!I", len(payload))`).

| Channel | Transport | Direction | Message `type` | Payload Schema Example |
| :--- | :--- | :--- | :--- | :--- |
| Control | TCP `5050` | Client $\rightarrow$ Server | `REGISTER` | `{"type": "REGISTER", "client_id": "NODE-01", "mac": "AA:BB:CC:DD:EE:FF", "os": "Windows 11"}` |
| Control | TCP `5050` | Server $\rightarrow$ Client | `ACK` | `{"type": "ACK", "message": "Registered NODE-01 on VigiLAN Server"}` |
| Telemetry | UDP `5051` | Client $\rightarrow$ Server | `TELEMETRY` | `{"type": "TELEMETRY", "client_id": "NODE-01", "cpu": 18.5, "ram": 62.0, "up_kbps": 12.4, "down_kbps": 45.1, "established": 8, "apps": ["Code.exe", "msedge.exe"]}` |
| Control | TCP `5050` | Server $\rightarrow$ Client | `ALERT` | `{"type": "ALERT", "message": "Security policy notice: close unauthorised sessions."}` |

---

## Quick Start & Local Development Testing

### 1. Environment Setup
Clone the repository, create an isolated virtual environment, and install dependencies on both the monitoring server and managed client nodes:

```bash
git clone https://github.com/akirra68/VigiLAN.git
cd VigiLAN
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Local Loopback Verification (Single Machine)
Contributors can test the entire system locally on a single machine using `127.0.0.1` across two terminals:

* **Terminal 1 — Start Central Monitor (`src/server.py`):**
  ```bash
  python src/server.py
  ```
* **Terminal 2 — Start Workstation Agent (`src/client.py`):**
  ```bash
  python src/client.py --server 127.0.0.1 --id NODE-01
  ```

### 3. Contributor Task Markers (`# TODO`)
* **Telemetry & Audit Logging (`src/telemetry_helper.py`):** Refine user-space application filtering and verify CSV audit formatting in `logs/lab_telemetry_log.csv`.
* **Server CLI Dashboard (`src/server.py`):** Add online/offline summary counters and truncate long `ACTIVE APPS` strings so console rows never wrap on narrow terminals.

* **Local CSV Audit Log:** Every 3-second telemetry sample is automatically appended to `logs/lab_telemetry_log.csv` with columns `timestamp, client_id, cpu_percent, ram_percent, up_kbps, down_kbps, established_tcp, active_apps`. Pass `--no-csv` to disable local CSV logging.
* **Local Loopback Smoke Test (Dev Only):** To verify dependencies before physical LAN testing, run `server.py` and `python src/client.py --server 127.0.0.1 --id NODE-01` on the same machine.

---

## Network Topologies & Deployment

VigiLAN supports standard switch-based LANs as well as **switchless direct-link deployments** using USB-to-Ethernet adapters:
* **Option A — Multi-Subnet Direct Binding (Recommended):** Assign separate `/24` subnets per server NIC (e.g., `192.168.10.1/24` on onboard RJ45 and `192.168.20.1/24` on USB-to-Ethernet). Because `src/server.py` binds to `0.0.0.0`, nodes across distinct subnets report into a single unified dashboard without Layer-2 bridging overhead.
* **Option B — OS Layer-2 Network Bridge:** Combine multiple physical Ethernet interfaces into a single unified `192.168.10.0/24` broadcast domain via OS network bridging.

See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) for Windows Firewall Private-profile commands, bridge driver troubleshooting (`netsh bridge`), and pre-flight `ping` checks.

---

## Roadmap

* [ ] Optional HMAC-SHA256 payload authentication for untrusted LAN segments
* [ ] Historical SQLite / Parquet telemetry persistence alongside CSV export
* [ ] Configurable CPU/RAM threshold triggers for automated alert dispatch
* [ ] Terminal UI (TUI) sparkline graphs for real-time bandwidth trends

---

## License

Distributed under the MIT License. See [`LICENSE`](LICENSE) for full terms.
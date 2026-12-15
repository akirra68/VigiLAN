# VigiLAN — Lightweight Dual-Protocol LAN Telemetry & Node Monitoring System

[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Protocol](https://img.shields.io/badge/Transport-Raw%20TCP%20%2B%20UDP-008080)](#wire-protocol-specification)
[![Dependency](https://img.shields.io/badge/psutil-7.2.2%2B-4B8BBE)](https://pypi.org/project/psutil/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)

**VigiLAN** is a lightweight, zero-broker client-server telemetry and workstation monitoring system engineered for air-gapped or local area networks (LAN). Built directly on raw POSIX/Winsock-compatible `socket` primitives in Python, VigiLAN combines reliable length-prefixed **TCP** control channels with low-latency **UDP** metric streaming to provide real-time fleet visibility, active browser tab & USB mass-storage auditing, fault-tolerant heartbeat tracking, and top-most desktop alerting without requiring internet connectivity.

---

## Key Capabilities

* **Hybrid Dual-Protocol Transport:**
  * **TCP (Port `5050`):** Connection-oriented control plane for node registration (`REGISTER` / `ACK`), immediate removable USB insertion alerts (`USB_EVENT`), and administrative alert dispatch (`ALERT` in both unicast and broadcast modes).
  * **UDP (Port `5051`):** Connectionless data plane streaming real-time host telemetry (`TELEMETRY`) every 3 seconds with near-zero network overhead (< 2 kbps per node).
* **Deterministic TCP Stream Framing:** Implements a 4-byte Big-Endian (`!I`) length-prefix header over TCP streams to eliminate packet fragmentation and sticky-packet boundary issues.
* **Foreground GUI & Active Browser Tab Inspection:** Enumerates visible top-level windows in Z-order via Win32 APIs (`EnumWindows`) to report active user-space applications and live browser tab titles (`Edge`, `Chrome`, `Firefox`, `Brave`, `Opera`, etc.) rather than noisy background OS services.
* **Removable USB Mass-Storage Auditing:** Detects mounted removable flash drives (`DRIVE_REMOVABLE`) with volume labels, triggers an instant TCP `USB_EVENT` to the server's `[USB SECURITY LOG]`, and records persistent evidence in CSV logs.
* **Native Top-Most Desktop Alerts & Headless Mode:** Displays non-blocking, always-on-top Windows alert dialogs (`MessageBoxW` + audio chime) even when terminal windows are minimized, and supports background execution via `pythonw.exe`.
* **Autonomous Watchdog Fault Detection:** Background server monitor thread continuously evaluates UDP heartbeat timestamps and transitions unresponsive nodes to `OFFLINE (TIMEOUT)` after a 10-second threshold.

---

## System Architecture

```text
+-----------------------------------+                       +-----------------------------------+
|         Managed Workstation       |                       |         Central Monitor           |
|          (src/client.py)          |                       |          (src/server.py)          |
|                                   |                       |                                   |
|  +-----------------------------+  |   TCP :5050 (Framed)  |  +-----------------------------+  |
|  | Registration, USB Event &   |<========================>|  | TCP Control, USB Security & |  |
|  | Top-Most Alert Client       |  |   REGISTER / ACK /    |  | Alert Dispatch Handler      |  |
|  +-----------------------------+  |   USB_EVENT / ALERT   |  +-----------------------------+  |
|                                   |                       |                 |                 |
|  +-----------------------------+  |   UDP :5051 (3s tick) |                 v                 |
|  | Telemetry, Tab & USB        |------------------------->|  +-----------------------------+  |
|  | Collector (telemetry_helper) |  |   JSON Metric Payload |  | UDP Receiver, Node State    |  |
|  +-----------------------------+  |                       |  | Table & 10s Watchdog Thread |  |
|                 |                 |                       |  +-----------------------------+  |
|                 v                 |                       |                 |                 |
|     [logs/lab_telemetry_log.csv]  |                       |    [Live Auto-Refresh CLI]      |
+-----------------------------------+                       +-----------------------------------+
```

---

## Repository Structure

```text
VigiLAN/
├── src/
│   ├── protocol.py           # Wire protocol constants, 4-byte TCP framing, and MAC utilities
│   ├── server.py             # Multithreaded TCP/UDP listener, watchdog monitor, and auto-refresh CLI
│   ├── client.py             # Node registration agent, USB event reporter, UDP emitter & pop-up listener
│   └── telemetry_helper.py   # Host metrics sampler, active tab/USB detector, and CSV audit writer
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
| Security | TCP `5050` | Client $\rightarrow$ Server | `USB_EVENT` | `{"type": "USB_EVENT", "client_id": "NODE-01", "drives": ["USB D: (KINGSTON)"]}` |
| Telemetry | UDP `5051` | Client $\rightarrow$ Server | `TELEMETRY` | `{"type": "TELEMETRY", "client_id": "NODE-01", "cpu": 18.5, "ram": 62.0, "up_kbps": 12.4, "down_kbps": 45.1, "established": 8, "apps": ["Code.exe", "Edge: Gemini"], "usb_drives": []}` |
| Control | TCP `5050` | Server $\rightarrow$ Client | `ALERT` | `{"type": "ALERT", "message": "Security policy notice: close unauthorised tabs."}` |

---

## Quick Start & Local Development Testing

### 1. Environment Setup
Clone the repository (or your forked repository), create an isolated virtual environment, and install dependencies on both the monitoring server and managed client nodes:

```bash
git clone https://github.com/akirra68/VigiLAN.git
cd VigiLAN
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Local Loopback Verification (Single Machine)
Test the entire system locally on a single machine using `127.0.0.1` across two terminals:

* **Terminal 1 — Start Central Monitor (`src/server.py`):**
  ```bash
  python src/server.py
  ```
* **Terminal 2 — Start Workstation Agent (`src/client.py`):**
  ```bash
  python src/client.py --server 127.0.0.1 --id NODE-01
  ```

### 3. Production / Headless Background Mode (Windows)
To run the client agent silently in the background without keeping a visible console window open on managed workstations, launch it using `pythonw.exe`:

```powershell
.venv\Scripts\pythonw.exe src/client.py --server 192.168.10.1 --id NODE-01
```

To terminate a background agent after a session ends:
```powershell
taskkill /F /IM pythonw.exe
```

### 4. Contributor Workflow & Task Markers (`# TODO`)
If you already forked this repository before the latest updates, click **Sync fork $\rightarrow$ Update branch** on your GitHub fork page (and run `git pull origin main` locally) before creating a feature branch:

```bash
git checkout main
git pull origin main
git checkout -b feat/your-feature-name
```

* **Server CLI Dashboard (`src/server.py`):** Add summary counters (`Total Online` / `Offline` nodes) in the header/footer and visual warning markers when `CPU%` or `RAM%` exceeds `85%`.

---

## Network Topologies & Deployment

VigiLAN supports standard switch-based LANs as well as **switchless direct-link deployments** using USB-to-Ethernet adapters:
* **Option A — Multi-Subnet Direct Binding (Recommended):** Assign separate `/24` subnets per server NIC (e.g., `192.168.10.1/24` on onboard RJ45 and `192.168.20.1/24` on USB-to-Ethernet). Because `src/server.py` binds to `0.0.0.0`, nodes across distinct subnets report into a single unified dashboard without Layer-2 bridging overhead.
* **Option B — OS Layer-2 Network Bridge:** Combine multiple physical Ethernet interfaces into a single unified `192.168.10.0/24` broadcast domain via OS network bridging.

See [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md) for complete IP addressing tables, firewall rules, and multi-node wiring diagrams.

---

## Roadmap

* [ ] Optional HMAC-SHA256 payload authentication for untrusted LAN segments
* [ ] Historical SQLite / Parquet telemetry persistence alongside CSV export
* [ ] Configurable CPU/RAM threshold triggers for automated alert dispatch
* [ ] Terminal UI (TUI) sparkline graphs for real-time bandwidth trends

---

## License

Distributed under the MIT License. See [`LICENSE`](LICENSE) for full terms.
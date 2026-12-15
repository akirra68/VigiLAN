# Physical LAN Deployment & Network Configuration Guide

VigiLAN is designed to run over dedicated Ethernet links without requiring internet access or external DHCP infrastructure. Below are reference deployment profiles for both **switch-based** and **switchless direct-link** environments.

---

## 1. Profile V1: 3-Node Switchless Virtual Star (1 Server + 2 Clients)

Ideal for compact environments using **2 straight-through UTP cables** and **1 USB-to-Ethernet adapter** attached to the central server (giving the server two physical NICs: onboard RJ45 + USB-to-Ethernet).

### Option A — Multi-Subnet Direct Binding (Recommended)
Because `src/server.py` binds to `0.0.0.0`, it listens simultaneously across separate `/24` subnets with zero Layer-2 bridging overhead.

| Host / Interface | Hostname | IPv4 Address | Subnet Mask | Launch Command (Foreground / Headless) |
| :--- | :--- | :--- | :--- | :--- |
| Server (Onboard RJ45) | `PC-SERVER` | `192.168.10.1` | `255.255.255.0` | `python src/server.py` |
| Server (USB-to-LAN) | `PC-SERVER` | `192.168.20.1` | `255.255.255.0` | *(handled automatically via 0.0.0.0)* |
| Workstation 1 | `NODE-01` | `192.168.10.2` | `255.255.255.0` | `python src/client.py --server 192.168.10.1 --id NODE-01` |
| Workstation 2 | `NODE-02` | `192.168.20.2` | `255.255.255.0` | `python src/client.py --server 192.168.20.1 --id NODE-02` |

> **Tip (Headless Workstation Mode):** Replace `python` with `pythonw` on client workstations to run the monitoring agent invisibly in the background while still displaying top-most Windows pop-up alerts.

### Option B — Windows Layer-2 Network Bridge (Single `192.168.10.0/24` Subnet)
Use this option when all nodes must reside within the same Layer-2 broadcast domain:
1. Open `ncpa.cpl` on the server host, select both Ethernet adapters, right-click, and choose **Bridge Connections**.
2. Assign static IPv4 `192.168.10.1` (`255.255.255.0`) to the resulting **Network Bridge** virtual interface.
3. Configure `NODE-01` (`192.168.10.2`) and `NODE-02` (`192.168.10.3`), both targeting `--server 192.168.10.1`.
4. *Driver Compatibility Note:* If a USB Ethernet chipset does not automatically enter promiscuous mode inside a Windows bridge, run an elevated Command Prompt and execute:
   ```cmd
   netsh bridge show adapter
   netsh bridge set adapter <ADAPTER_ID> forcecompatmode=enable
   ```

---

## 2. Profile V2: 4-Node Switchless Deployment (1 Server + 3 Clients)

When **2 USB-to-Ethernet adapters** and **3 straight-through UTP cables** are available, choose either **Star 3-Client** or **Hybrid Star-Chain**:

### Variant 1: Star 3-Client (Both USB-to-Ethernet Adapters on Server)

#### Option A: Triple-Subnet Direct Binding (Recommended)

| Host / Interface | Hostname | IPv4 Address | Subnet Mask | Agent Launch Command |
| :--- | :--- | :--- | :--- | :--- |
| Server (Onboard RJ45) | `PC-SERVER` | `192.168.10.1` | `255.255.255.0` | `python src/server.py` |
| Server (USB-to-LAN #1) | `PC-SERVER` | `192.168.20.1` | `255.255.255.0` | *(handled automatically via 0.0.0.0)* |
| Server (USB-to-LAN #2) | `PC-SERVER` | `192.168.30.1` | `255.255.255.0` | *(handled automatically via 0.0.0.0)* |
| Workstation 1 | `NODE-01` | `192.168.10.2` | `255.255.255.0` | `python src/client.py --server 192.168.10.1 --id NODE-01` |
| Workstation 2 | `NODE-02` | `192.168.20.2` | `255.255.255.0` | `python src/client.py --server 192.168.20.1 --id NODE-02` |
| Workstation 3 | `NODE-03` | `192.168.30.2` | `255.255.255.0` | `python src/client.py --server 192.168.30.1 --id NODE-03` |

#### Option B: Windows Layer-2 Network Bridge (Single `192.168.10.0/24` Subnet)
Select all three Ethernet interfaces on the server in `ncpa.cpl`, click **Bridge Connections**, and assign `192.168.10.1` (`255.255.255.0`) to the **Network Bridge** adapter:

| Host / Interface | Hostname | IPv4 Address | Subnet Mask | Agent Launch Command |
| :--- | :--- | :--- | :--- | :--- |
| Server (`Network Bridge`) | `PC-SERVER` | `192.168.10.1` | `255.255.255.0` | `python src/server.py` |
| Workstation 1 | `NODE-01` | `192.168.10.2` | `255.255.255.0` | `python src/client.py --server 192.168.10.1 --id NODE-01` |
| Workstation 2 | `NODE-02` | `192.168.10.3` | `255.255.255.0` | `python src/client.py --server 192.168.10.1 --id NODE-02` |
| Workstation 3 | `NODE-03` | `192.168.10.4` | `255.255.255.0` | `python src/client.py --server 192.168.10.1 --id NODE-03` |

### Variant 2: Hybrid Star-Chain (1 Adapter on Server, 1 Adapter on `NODE-01`)
Bridge both NICs on `PC-SERVER` (`192.168.10.1/24`) and enable **Bridge Connections** across `NODE-01`'s two NICs (`192.168.10.2/24`) so frames from `NODE-03` (`192.168.10.4/24`) traverse `NODE-01` transparently to the server. All three clients target `--server 192.168.10.1` (using `.2`, `.3`, and `.4`).

---

## 3. Host Firewall & Verification Checklist (Windows)

Isolated Ethernet links without a default gateway are classified as **Public** networks by Windows, which blocks inbound ICMP (`ping`) and Python socket listeners by default.

1. **Set Network Profile to Private** via an elevated PowerShell prompt on every machine:
   ```powershell
   Get-NetConnectionProfile | Set-NetConnectionProfile -NetworkCategory Private
   ```
2. **Verify Physical Link Connectivity** from each client before starting the agent:
   ```cmd
   ping 192.168.10.1
   ```
3. **Packet Inspection Filters (Wireshark):**
   * Control, registration, USB security events & alerts: `tcp.port == 5050`
   * Periodic workstation telemetry stream (3s interval): `udp.port == 5051`
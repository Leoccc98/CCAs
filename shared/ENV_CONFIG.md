# CCPM Experiment Environment Configuration

> Generated: 2026-03-12 | Ubuntu 22.04.5 | VirtualBox

---

## 1. Network Topology

```
┌─────────────────┐         vboxnet0            ┌──────────┐         vboxnet1            ┌───────────────┐
│ client1-normal  │    192.168.56.0/24           │  router  │    192.168.57.0/24           │ server-quiche │
│ enp0s3: .102    ├─────────────────────────────►│ enp0s3: .50  │◄─────────────────────────┤ enp0s3: .10   │
│ enp0s8: NAT     │                              │ enp0s8: 57.1 │                          │ enp0s8: NAT   │
├─────────────────┤                              │ enp0s9: NAT  │                          └───────────────┘
│ client2-selfish │                              └──────────┘
│ enp0s3: .103    ├──────────────────────────────►
│ enp0s8: NAT     │
└─────────────────┘

Host vboxnet0: 192.168.56.254/24 (DHCP off)
Host vboxnet1: 192.168.57.254/24 (DHCP off)
```

## 2. VM Hardware

| VM | CPU | RAM | Disk | Graphics | NIC promisc |
|---|---|---|---|---|---|
| client1-normal | 2 | 4096 MB | 30 GB VDI | VMSVGA 128MB | deny |
| client2-selfish | 2 | 4096 MB | 30 GB VDI | VMSVGA 128MB | deny |
| router | 2 | 4096 MB | 30 GB VDI | VMSVGA 128MB | allow-vms (NIC1,2) |
| server-quiche | 4 | 6144 MB | 40 GB VDI | VMSVGA 128MB | deny |

All: clipboard bidirectional, drag-and-drop bidirectional, Guest Additions installed.

## 3. SSH Access (Host → VM via NAT Port Forwarding)

```bash
ssh -p 2201 client1@localhost   # client1-normal
ssh -p 2202 client2@localhost   # client2-selfish
ssh -p 2203 router@localhost    # router
ssh -p 2204 server@localhost    # server-quiche
```

- Auth: key-based (`~/.ssh/id_ed25519`)
- All VMs: passwordless sudo via `/etc/sudoers.d/<username>`

## 4. Netplan Configuration

All VMs use `renderer: networkd`, config at `/etc/netplan/01-network-manager-all.yaml`.

### client1-normal

```yaml
network:
  version: 2
  renderer: networkd
  ethernets:
    enp0s3:
      addresses: [192.168.56.102/24]
      routes:
        - to: 192.168.57.0/24
          via: 192.168.56.50
    enp0s8:
      dhcp4: true
```

### client2-selfish

Same as client1, except `enp0s3` address: `192.168.56.103/24`.

### router

```yaml
network:
  version: 2
  renderer: networkd
  ethernets:
    enp0s3:
      addresses: [192.168.56.50/24]
    enp0s8:
      addresses: [192.168.57.1/24]
    enp0s9:
      dhcp4: true
```

### server-quiche

```yaml
network:
  version: 2
  renderer: networkd
  ethernets:
    enp0s3:
      addresses: [192.168.57.10/24]
      routes:
        - to: 192.168.56.0/24
          via: 192.168.57.1
    enp0s8:
      dhcp4: true
```

## 5. Router: TC Shaping

### IP Forwarding

```
net.ipv4.ip_forward=1  (persistent in /etc/sysctl.conf)
```

### Kernel Modules (`/etc/modules-load.d/tc.conf`)

```
ifb
sch_netem
sch_htb
```

### TC Script (`/usr/local/bin/setup-tc.sh`)

```bash
#!/bin/bash
set -e

# Clear
tc qdisc del dev enp0s8 root    2>/dev/null || true
tc qdisc del dev enp0s8 ingress 2>/dev/null || true
ip link del ifb1                2>/dev/null || true

# DATA path: enp0s8 egress → htb 50mbit + netem 15ms/0.3%
tc qdisc add dev enp0s8 root handle 1: htb default 10
tc class add dev enp0s8 parent 1: classid 1:10 htb rate 50mbit burst 20k
tc qdisc add dev enp0s8 parent 1:10 handle 10: netem delay 15ms loss 0.3%

# ACK path: enp0s8 ingress → ifb1 → netem 15ms/0.3%
modprobe ifb
ip link add ifb1 type ifb
ip link set ifb1 up
tc qdisc add dev enp0s8 ingress
tc filter add dev enp0s8 parent ffff: \
    protocol ip u32 match u32 0 0 \
    action mirred egress redirect dev ifb1
tc qdisc add dev ifb1 root handle 1: netem delay 15ms loss 0.3%
```

### Systemd Service (`/etc/systemd/system/tc-shaping.service`)

```ini
[Unit]
Description=TC shaping for QUIC CCPM experiment
After=network.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/bin/setup-tc.sh

[Install]
WantedBy=multi-user.target
```

Status: enabled, starts on boot.

## 6. Client Software (client1 & client2)

| Component | Detail |
|---|---|
| Python venv | `~/quic-env` (Python 3.10) |
| aioquic | 1.3.0 (pip, no examples module) |
| quiche-client | `~/quiche-client` (copied from server build) |
| Work dirs | `~/qlogs`, `~/pcaps`, `~/test-files` |
| Test file | `~/test-files/100MB.bin` (100MB random) |

### Download command

```bash
~/quiche-client --no-verify \
    --dump-responses ~/downloads/ \
    https://192.168.57.10:4433/100MB.bin
```

> `--dump-responses <dir>` saves response to directory.
> `--body <file>` is for upload (request body), NOT for saving downloads.

## 7. Server Software (server-quiche)

| Component | Detail |
|---|---|
| Rust | 1.94.0 |
| quiche repo | `~/quiche` (with boringssl submodule) |
| Build deps | cmake, pkg-config, libssl-dev, **libclang-dev** |
| Server binary | `~/quiche/target/release/quiche-server` |
| Client binary | `~/quiche/target/release/quiche-client` |
| TLS cert | `~/quiche/apps/src/bin/cert.pem` (self-signed, 365 days, CN=quic-test) |
| TLS key | `~/quiche/apps/src/bin/pkey.pem` |
| Web root | `~/www/` with `100MB.bin` |

### Build commands

```bash
source ~/.cargo/env
cd ~/quiche
cargo build --release -p quiche_apps    # builds quiche-server & quiche-client
```

> Do NOT use `cargo build --release --examples` — those example binaries have no CLI args.

### Start server

```bash
~/quiche/target/release/quiche-server \
    --listen 192.168.57.10:4433 \
    --root ~/www/ \
    --cert ~/quiche/apps/src/bin/cert.pem \
    --key ~/quiche/apps/src/bin/pkey.pem \
    --no-retry
```

### quiche-server key options

```
--cc-algorithm NAME    Congestion control: cubic (default), reno, bbr, bbr2
--max-data BYTES       Connection flow control [default: 10000000]
--max-stream-data      Per-stream flow control [default: 1000000]
--idle-timeout MS      Idle timeout [default: 30000]
--disable-hystart      Disable HyStart++
--no-retry             Disable stateless retry
--early-data           Enable 0-RTT
```

## 8. Shared Folder

| Host path | VM mount point |
|---|---|
| `~/Documents/CCPM/shared` | `/mnt/shared` (auto-mount) |

VM users must be in `vboxsf` group: `sudo usermod -aG vboxsf $USER`

### Directory Structure

```
shared/
├── ENV_CONFIG.md          # This file
├── run_experiment.sh      # One-click experiment runner
├── captures/              # All pcap files (auto-generated)
└── keylog/                # TLS key logs for Wireshark decryption
```

## 9. Packet Capture & TLS Decryption

### 4-Point Capture Architecture

```
 client1 (enp0s3)          router (enp0s3)    router (enp0s8)         server (enp0s3)
    [capture 1]     ─────►   [capture 2]   ──tc shaping──   [capture 3]   ─────►   [capture 4]
  client real tx/rx         before shaping                 after shaping          server real tx/rx
```

All VMs have `/usr/local/bin/capture.sh` deployed:

```bash
# Usage: sudo capture.sh <name> [interface] [filter]
sudo capture.sh baseline enp0s3 "udp port 4433"
```

Output: `/mnt/shared/captures/<name>_<YYYYMMDD_HHMMSS>.pcap`

### TLS Key Log (SSLKEYLOGFILE)

QUIC traffic is encrypted. To decrypt in Wireshark, both server and client export TLS session keys via the `SSLKEYLOGFILE` environment variable (standard BoringSSL/OpenSSL mechanism).

- Keys are **appended** to the file — no need to re-export per connection
- Server and client key logs contain identical session keys; loading either one is sufficient
- Key logs are saved to `/mnt/shared/keylog/`

Manual usage:

```bash
# Server
SSLKEYLOGFILE=/mnt/shared/keylog/server_keys.log ~/quiche/target/release/quiche-server --listen 192.168.57.10:4433 ...

# Client
SSLKEYLOGFILE=/mnt/shared/keylog/client1_keys.log ~/quiche-client --no-verify ...
```

### Wireshark Setup (one-time)

Edit → Preferences → Protocols → TLS → (Pre)-Master-Secret log filename:

```
~/Documents/CCPM/shared/keylog/<experiment>_server_keys.log
```

After setting this, open any pcap and QUIC frames will be decrypted automatically.

### One-Click Experiment Runner

`run_experiment.sh` automates the full workflow: start 4 captures → start server → client download → stop all → report.

```bash
# Usage
~/Documents/CCPM/shared/run_experiment.sh <experiment_name> [cc_algorithm]

# Examples
~/Documents/CCPM/shared/run_experiment.sh baseline cubic
~/Documents/CCPM/shared/run_experiment.sh test_reno reno
~/Documents/CCPM/shared/run_experiment.sh test_bbr bbr
```

What it does:
1. Starts tcpdump on 4 capture points (client1, router×2, server)
2. Starts quiche-server with specified CC algorithm and SSLKEYLOGFILE
3. Runs quiche-client download (100MB) with SSLKEYLOGFILE
4. Stops all captures and server
5. Reports output file locations

Generated files per experiment:

```
captures/
├── <name>_client1_<timestamp>.pcap      # Client real traffic
├── <name>_router_s3_<timestamp>.pcap    # Router client-side (pre-shaping)
├── <name>_router_s8_<timestamp>.pcap    # Router server-side (post-shaping)
└── <name>_server_<timestamp>.pcap       # Server real traffic

keylog/
├── <name>_client1_keys.log
└── <name>_server_keys.log
```

## 9. Known Gotchas

1. **VirtualBox promisc AllowAll** causes packet duplication on host-only networks → use `deny` on clients/server, `allow-vms` on router only.
2. **Host-only adapter IP conflict**: host vboxnet IP must differ from any VM IP. Host uses .254 to avoid clash with router (.50, .1).
3. **aioquic pip package** does not include `aioquic.examples` module. Use `quiche-client` binary or install aioquic from git source.
4. **quiche examples vs quiche_apps**: `cargo build --examples` builds toy examples with no CLI. Use `cargo build -p quiche_apps` for the real server/client.
5. **libclang-dev** required for quiche build (bindgen crate needs it for BoringSSL).
6. **SSH host keys**: fresh Ubuntu VMs may lack host keys — run `sudo ssh-keygen -A` if sshd fails to start.
7. **networkd not running by default** on Ubuntu Desktop — must `sudo systemctl enable systemd-networkd` before netplan with `renderer: networkd` works.

## 10. Validation Results (2026-03-12)

| Check | Expected | Actual |
|---|---|---|
| client1 → server RTT | ~33ms | avg ~47ms (acceptable with VM overhead) |
| Packet loss (ping 20) | ~0% | 0% |
| tc qdisc enp0s8 | htb + netem | ✓ |
| tc qdisc ifb1 | netem | ✓ |
| 100MB QUIC download | complete | ✓ (file intact) |
| tcpdump capture | UDP 4433 | ✓ (218MB pcap) |

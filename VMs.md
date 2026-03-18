## 完整分层计划

------

## LAYER 0：宿主机准备（建 VM 之前，做一次）

**L0.1 VirtualBox Host-Only 网络**

- 打开 File → Host Network Manager
- 确认 `vboxnet0` 存在，IP `192.168.56.1/24`，禁用 DHCP
- 确认 `vboxnet1` 存在，IP `192.168.57.1/24`，禁用 DHCP
- 若不存在则新建

**L0.2 ISO 就位**

- 确认 `ubuntu-22.04.5-desktop-amd64.iso` 路径已知

------

## LAYER 1：在 VirtualBox 里创建四台 VM（纯 GUI 操作）

> 此层只做 VM 硬件定义，不启动、不安装系统。

### L1.1 client1-normal

| 项目  | 值                                                 |
| ----- | -------------------------------------------------- |
| 名称  | `client1-normal`                                   |
| 类型  | Linux / Ubuntu 64-bit                              |
| CPU   | 2 核                                               |
| RAM   | 4096 MB                                            |
| 磁盘  | 30 GB VDI 动态分配                                 |
| 网卡1 | Host-Only **vboxnet0**，混杂模式 AllowAll，82540EM |
| 网卡2 | NAT，82540EM                                       |
| 光驱  | 挂载 ubuntu-22.04.5 ISO                            |

### L1.2 client2-selfish

与 client1-normal 完全相同，仅名称改为 `client2-selfish`，**单独新建磁盘**，不共享。

### L1.3 router

| 项目  | 值                                                 |
| ----- | -------------------------------------------------- |
| 名称  | `router`                                           |
| CPU   | 2 核                                               |
| RAM   | 4096 MB                                            |
| 磁盘  | 30 GB VDI                                          |
| 网卡1 | Host-Only **vboxnet0**，混杂模式 AllowAll，82540EM |
| 网卡2 | Host-Only **vboxnet1**，混杂模式 AllowAll，82540EM |
| 网卡3 | NAT，82540EM                                       |
| 光驱  | 挂载 ISO                                           |

### L1.4 server-quiche

| 项目  | 值                                                 |
| ----- | -------------------------------------------------- |
| 名称  | `server-quiche`                                    |
| CPU   | 4 核                                               |
| RAM   | 6144 MB                                            |
| 磁盘  | 40 GB VDI                                          |
| 网卡1 | Host-Only **vboxnet1**，混杂模式 AllowAll，82540EM |
| 网卡2 | NAT，82540EM                                       |
| 光驱  | 挂载 ISO                                           |

------

## LAYER 2：操作系统安装（四台 VM 逐一启动安装）

> 每台 VM 的安装步骤完全相同。

**L2.1 安装选项**

- Language: English
- 选 **Minimal installation**
- 不勾选第三方驱动
- 磁盘：Erase disk and install Ubuntu（整盘安装）
- 时区：按实际选（建议统一，方便 pcap 时间戳对齐）
- 用户名：各台 VM 建议用有意义的名字区分（如 `client1`、`router` 等）

**L2.2 安装完成后，立即做的三件事**

```bash
# 1. 更新系统
sudo apt update && sudo apt upgrade -y

# 2. 安装基础工具（四台 VM 均执行）
sudo apt install -y \
    net-tools openssh-server git curl wget \
    build-essential dkms linux-headers-$(uname -r) \
    tcpdump vim python3-pip python3-venv

# 3. 安装 Guest Additions
# VirtualBox 菜单 → Devices → Insert Guest Additions CD Image
sudo mount /dev/cdrom /mnt
sudo /mnt/VBoxLinuxAdditions.run
sudo reboot
```

**L2.3 重启后，确认接口命名**

```bash
ip link show
# 记录每块网卡的名称和 MAC 地址
# 通常: Adapter1→enp0s3, Adapter2→enp0s8, Adapter3(Router)→enp0s9
# 若命名不符，后续 netplan 用 MAC 绑定
```

------

## LAYER 3：网络配置（四台 VM 分别操作）

> 此层完成后，四台 VM 之间应能互相 ping 通。

**L3.1 备份原 netplan**

```bash
sudo cp /etc/netplan/00-installer-config.yaml \
        /etc/netplan/00-installer-config.yaml.bak
```

**L3.2 写入各自 netplan**

client1-normal（`/etc/netplan/00-installer-config.yaml`）：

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

client2-selfish：同上，`enp0s3` 地址改为 `192.168.56.103/24`。

router：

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

server-quiche：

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

**L3.3 应用并验证**

```bash
sudo netplan apply

# Router 上开启 IP 转发（先临时验证）
sudo sysctl -w net.ipv4.ip_forward=1

# 从 client1 测试全链路
ping 192.168.56.50    # → Router
ping 192.168.57.10    # → Server（要求 Router 已开转发）
```

全部 ping 通后，进入 Layer 4。

------

## LAYER 4：各 VM 专项配置

### L4-A：Router 专项

**L4-A.1 IP 转发持久化**

```bash
echo "net.ipv4.ip_forward=1" | sudo tee -a /etc/sysctl.conf
sudo sysctl -p
```

**L4-A.2 tc 脚本**

```bash
sudo tee /usr/local/bin/setup-tc.sh << 'EOF'
#!/bin/bash
set -e

# 清理
tc qdisc del dev enp0s8 root    2>/dev/null || true
tc qdisc del dev enp0s8 ingress 2>/dev/null || true
ip link del ifb1                2>/dev/null || true

# DATA 路径: enp0s8 egress
tc qdisc add dev enp0s8 root handle 1: htb default 10
tc class add dev enp0s8 parent 1: classid 1:10 htb rate 50mbit burst 20k
tc qdisc add dev enp0s8 parent 1:10 handle 10: netem delay 15ms loss 0.3%

# ACK 路径: enp0s8 ingress → ifb1
modprobe ifb
ip link add ifb1 type ifb
ip link set ifb1 up

tc qdisc add dev enp0s8 ingress
tc filter add dev enp0s8 parent ffff: \
    protocol ip u32 match u32 0 0 \
    action mirred egress redirect dev ifb1

tc qdisc add dev ifb1 root handle 1: netem delay 15ms loss 0.3%

echo "[OK] tc rules applied"
tc qdisc show dev enp0s8
tc qdisc show dev ifb1
EOF

sudo chmod +x /usr/local/bin/setup-tc.sh
```

**L4-A.3 systemd 服务**

```bash
sudo tee /etc/systemd/system/tc-shaping.service << 'EOF'
[Unit]
Description=TC shaping for QUIC CCPM experiment
After=network.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/bin/setup-tc.sh

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable tc-shaping
sudo systemctl start tc-shaping

# 验证
sudo systemctl status tc-shaping
```

------

### L4-B：Client-1 & Client-2 专项

两台 Client 执行完全相同的步骤：

```bash
# 建立 venv
python3 -m venv ~/quic-env
source ~/quic-env/bin/activate

# 安装 aioquic
pip install aioquic

# 验证
python3 -c "import aioquic; print(aioquic.__version__)"

# 建立工作目录
mkdir -p ~/qlogs ~/pcaps ~/test-files

# 生成测试文件（上传用）
dd if=/dev/urandom of=~/test-files/100MB.bin bs=1M count=100
```

------

### L4-C：Server 专项

```bash
# Rust toolchain
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh
source ~/.cargo/env

# 编译依赖
sudo apt install -y cmake pkg-config libssl-dev

# 克隆 quiche
git clone --recursive https://github.com/cloudflare/quiche ~/quiche
cd ~/quiche

# 编译（约 10-15 分钟）
cargo build --release --examples

# 生成自签名证书
openssl req -x509 -newkey rsa:4096 -nodes \
    -keyout ~/quiche/apps/src/bin/pkey.pem \
    -out    ~/quiche/apps/src/bin/cert.pem \
    -days 365 -subj "/CN=quic-test"

# 准备服务根目录
mkdir -p ~/www
dd if=/dev/urandom of=~/www/100MB.bin bs=1M count=100
```

------

## LAYER 5：端到端验证（所有 VM 就位后）

**L5.1 tc 规则验证（Router）**

```bash
tc qdisc show dev enp0s8   # 应有 htb + netem
tc qdisc show dev ifb1     # 应有 netem
```

**L5.2 RTT 验证（Client-1）**

```bash
ping -c 20 192.168.57.10
# 期望: rtt avg ≈ 33ms
```

**L5.3 启动抓包（Router）**

```bash
sudo tcpdump -i enp0s3 -w ~/captures/baseline.pcap udp port 4433 &
```

**L5.4 启动 Server**

```bash
cd ~/quiche
cargo run --release --example server -- \
    --listen 192.168.57.10:4433 \
    --root ~/www/ \
    --cert apps/src/bin/cert.pem \
    --key  apps/src/bin/pkey.pem
```

**L5.5 Client 发起传输测试**

```bash
source ~/quic-env/bin/activate
python3 -m aioquic.examples.http3_client \
    --ca-certs ~/quiche/apps/src/bin/cert.pem \
    https://192.168.57.10:4433/100MB.bin \
    --output-dir ~/downloads/
```

**L5.6 验收标准**

| 检查项                   | 期望结果                           |
| ------------------------ | ---------------------------------- |
| Client-1 → Server ping   | ≈ 33 ms                            |
| tcpdump 捕获到 QUIC 流量 | pcap 文件非空，含 UDP 4433         |
| 传输完成无崩溃           | 100MB 文件完整下载                 |
| `tc qdisc show`          | enp0s8 有 htb+netem，ifb1 有 netem |

------

## 依赖关系总览

```
L0（宿主机）
  └─ L1（建 VM 硬件）
       └─ L2（安装 OS）
            └─ L3（网络配置，四台并行）
                 ├─ L4-A（Router tc 规则）
                 ├─ L4-B（Client aioquic）
                 └─ L4-C（Server quiche 编译）
                      └─ L5（端到端验证）
```

L3 完成之前，L4 各分支无法验证；L4 全部完成之前，不要进入 L5。
# QUIC 拥塞窗口被动估计 — 实验报告

## 一、研究背景与目标

**核心问题**：在不解密 QUIC 流量的前提下，仅通过中间节点（路由器）观测到的 IP/UDP 头部信息（包大小、时间戳、方向），被动估计发送端的拥塞窗口（cwnd）。

**约束条件**：路由器无法看到 QUIC 传输层信息（ACK、包序号、帧类型），因为 QUIC 除握手阶段外全部加密。

**与相关工作的区别**：
- **Nebby (SIGCOMM 2024)** 在客户端端点进行 CCA 识别，可直接计算精确的 Bytes in Flight
- **本工作**从中间节点出发，信息量更少，是一个互补的视角
- cwnd 轨迹估计是 CCA 识别的上游问题：拿到 cwnd 曲线后，线性增长=Reno、三次曲线=CUBIC、探测-排空=BBR

## 二、实验环境

| 组件 | 配置 |
|------|------|
| 拓扑 | Client VM ←→ Router VM ←→ Server VM（VirtualBox，Host-Only 网络） |
| QUIC 实现 | quiche（Cloudflare），Rust 编译 |
| CCA | NewReno（RFC 9002，quiche 默认） |
| 链路仿真 | `tc netem`（Router 上 enp0s8 双向整形） |
| 传输文件 | 100MB 随机数据 |
| 地面真值 | quiche qlog（`.sqlog`，JSON-SEQ 格式，`QLOGDIR` 环境变量启用） |
| 捕获点 | Router enp0s8 上 `tcpdump`（同时观测双向流量） |

## 三、方法论

### 3.1 方法可行性分析

| 方法 | 可行性 | 原因 |
|------|:------:|------|
| 突发/飞行窗分析 | ✗ | quiche 默认启用 pacing，消除了突发边界 |
| Spin Bit RTT × 速率 | ✗ | quiche 未实现 spin bit |
| 握手 RTT × 速率 | △ | 仅提供连接初始的单个 RTT 样本 |
| ACK 时钟估计 | ✓ | 不依赖 spin bit，对 pacing 鲁棒 |
| **Rate × RTT 滑动窗口** | **✓** | **最终采用的方法** |

### 3.2 包分类验证

通过分析路由器 pcap，验证了基于包大小的 ACK/数据分类假设：

| 方向 | UDP 载荷中位数 | 分类准确率 |
|------|:-:|:-:|
| Server→Client（数据） | 1350 B | 100.0% |
| Client→Server（ACK） | 49 B | 99.9% |

**最优阈值：75 字节**。双峰分离极为清晰。

### 3.3 RTT 估计（核心发现）

| RTT 估计方法 | 估计值 | 实际 RTT（qlog） | 问题 |
|-------------|:------:|:------:|------|
| 数据→ACK 延迟（最近包） | ~4 ms | ~51 ms | 连续发送时测量的是包间距，不是 RTT |
| 发送间隙（gap-based） | ~25 ms | ~51 ms | 低估 ~40% |
| **握手 RTT** | **41 ms** | ~51 ms | **最可靠** |

### 3.4 最终算法：Rate × RTT

1. 从 QUIC Initial 握手交换中提取 RTT
2. 以 RTT 为窗口大小，RTT/4 为滑动步长
3. 在每个窗口内累加数据包字节数（Server→Client，UDP > 75B）
4. 窗口内字节数 ≈ cwnd
5. 移动中位数平滑（窗口 = 11）

---

## 四、Phase 1 结果（可行性验证）

### 4.1 Mild 配置（15ms 延迟，3ms 抖动，0.1% 丢包，单次）

| 指标 | 值 |
|------|:--:|
| Pearson r | **0.83** |
| MAE | 2,029 B（**1.7 个包**） |
| 平均相对误差 | 13.4% |
| 中位相对误差 | **5.0%** |
| 拥塞避免阶段 r | 0.82 |
| 丢包恢复阶段 r | 0.73 |

### 4.2 Deterministic 配置（15ms 延迟，无丢包，单次）

| 指标 | 值 |
|------|:--:|
| Pearson r | **0.93** |
| 拥塞避免 r | 0.93 |

### 4.3 各方法对比

| 方法 | RTT 来源 | Pearson r | 中位 RE | MAE（包） |
|------|----------|:---------:|:-------:|:---------:|
| ACK 时钟 | gap-based | 0.17 | 52.2% | 6.5 |
| Flight 计数器 | gap-based | 0.17 | 52.2% | 6.5 |
| Rate×RTT | gap-based | 0.53 | 35.5% | 5.0 |
| **Rate×RTT** | **握手 RTT** | **0.83** | **5.0%** | **1.7** |

---

## 五、Phase 2 结果（统计验证与敏感性分析）

> 状态：进行中

### 5.1 多轮实验（Mild 配置，N=5，NewReno）

**配置**：15ms 延迟，3ms 抖动（正态），0.1% 丢包（25% 相关），50Mbit 限速

| 指标 | 均值 ± 95% CI | 中位数 | 范围 |
|------|:--:|:--:|:--:|
| **Pearson r** | **0.789 ± 0.040** | 0.798 | [0.721, 0.843] |
| MAE (bytes) | 5673 ± 3914 | 3697 | [2427, 13418] |
| MRE | 0.395 ± 0.289 | 0.249 | [0.169, 0.971] |
| 中位 RE | 0.383 ± 0.296 | 0.241 | [0.140, 0.974] |
| **拥塞避免 r** | **0.879 ± 0.044** | 0.894 | [0.798, 0.930] |
| **丢包恢复 r** | **0.812 ± 0.012** | 0.810 | [0.794, 0.830] |
| 握手 RTT (ms) | 67.95 ± 20.66 | 58.96 | [49.48, 108.50] |
| 传输时间 (s) | 487.2 ± 12.6 | 493.7 | [468.5, 501.2] |

**观察**：
- Pearson r 在 0.72-0.84 之间，均值 0.79，拥塞避免阶段 r 均值 0.88
- run_001 握手 RTT 异常偏高（108.5ms vs 其余 50-67ms），导致该轮 r 偏低、MAE 偏高
- **握手 RTT 的准确性是估计精度的主要瓶颈**：RTT 偏差直接映射为 cwnd 估计偏差
- MRE 方差较大（0.17-0.97），主要受 RTT 异常值驱动；中位 RE 更稳定

### 5.2 敏感性分析（delay/jitter/loss 矩阵）

> 待完成

### 5.3 CUBIC CCA 测试

> 待完成

---

## 六、代码结构

```
CCPM/
├── estimator/
│   ├── cwnd_estimator.py          # 4 种估计方法（Rate×RTT 为主）
│   └── qlog_parser.py             # 解析 quiche .sqlog 地面真值
├── analysis/
│   ├── packet_size_distribution.py # 包大小分布验证
│   └── validate_cwnd.py           # 估计 vs 真值对比、分阶段分析
├── scripts/
│   ├── setup_tc_random.sh         # tc netem 多配置（已部署到 Router）
│   ├── run_experiment_v2.sh       # 多轮实验运行器（含 qlog）
│   └── analyze_experiment.sh      # 批量分析管线
├── shared/experiments/            # 实验数据
│   ├── validate_sync/             # Phase 1: deterministic
│   ├── validate_mild/             # Phase 1: mild
│   └── validate_moderate/         # Phase 1: moderate
└── REPORT.md                      # 本报告
```

#!/usr/bin/env python3
"""ACK-clocking based cwnd estimator from router pcap.

Estimates the sender's congestion window passively from a middlebox
capture using only IP/UDP headers (packet size, timestamp, direction).

Three estimation methods:
1. ACK-clocking: sum DATA bytes in RTT window before each ACK
2. Inter-ACK: bytes between consecutive ACKs, scaled to RTT
3. Flight-counter: track cumulative sent/acked bytes, difference = in-flight

Usage:
    python3 cwnd_estimator.py <pcap_file> [options]

Output: CSV with columns: time_s, estimated_cwnd_bytes
"""

import argparse
import csv
import sys
from dataclasses import dataclass

import dpkt
import numpy as np


@dataclass
class Packet:
    timestamp: float   # seconds (absolute)
    size: int          # full frame bytes
    direction: str     # 's2c' or 'c2s'
    udp_payload: int   # UDP payload length


def parse_pcap(pcap_path, server_ip):
    """Parse pcap into list of Packet objects."""
    packets = []

    with open(pcap_path, "rb") as f:
        try:
            pcap = dpkt.pcap.Reader(f)
        except ValueError:
            pcap = dpkt.pcapng.Reader(f)

        for ts, buf in pcap:
            try:
                eth = dpkt.ethernet.Ethernet(buf)
                if not isinstance(eth.data, dpkt.ip.IP):
                    continue
                ip = eth.data
                if not isinstance(ip.data, dpkt.udp.UDP):
                    continue
                udp = ip.data
            except (dpkt.dpkt.NeedData, dpkt.dpkt.UnpackError):
                continue

            src_ip = ".".join(str(b) for b in ip.src)
            direction = "s2c" if src_ip == server_ip else "c2s"
            udp_payload_len = len(udp.data)

            packets.append(Packet(
                timestamp=ts,
                size=len(buf),
                direction=direction,
                udp_payload=udp_payload_len,
            ))

    return packets


def estimate_handshake_rtt(packets):
    """Estimate RTT from QUIC handshake as seen from router.

    From the router's perspective:
      t1: Client Initial passes through (c2s, ≥1200B)
      t2: Server response passes through (s2c)
      t3: Client response passes through (c2s)

    RTT ≈ t3 - t1 (one full round trip as seen from the middle).
    But this is actually 1 RTT only if the router is equidistant.
    More precisely: RTT_router = (t2-t1) + (t3-t2) which is the same as t3-t1.

    For a better estimate, use (t3-t2) * 2 if the router is close to the server,
    or (t2-t1) * 2 if close to the client. Since we don't know, use t3-t1
    and also return half-RTT estimates for calibration.
    """
    first_c2s = None
    for p in packets:
        if p.direction == "c2s" and p.udp_payload >= 1200:
            first_c2s = p
            break
    if first_c2s is None:
        return None

    first_s2c = None
    for p in packets:
        if p.direction == "s2c" and p.timestamp > first_c2s.timestamp:
            first_s2c = p
            break
    if first_s2c is None:
        return None

    client_resp = None
    for p in packets:
        if p.direction == "c2s" and p.timestamp > first_s2c.timestamp:
            client_resp = p
            break

    if client_resp is None:
        return (first_s2c.timestamp - first_c2s.timestamp) * 2

    # Full handshake round trip as seen from router
    full_rtt = client_resp.timestamp - first_c2s.timestamp
    # Half-RTT estimates
    half1 = first_s2c.timestamp - first_c2s.timestamp  # c→s leg
    half2 = client_resp.timestamp - first_s2c.timestamp  # s→c leg

    print(f"  Handshake timing: C→S={half1*1000:.1f}ms, S→C={half2*1000:.1f}ms, total={full_rtt*1000:.1f}ms")

    return full_rtt


class RTTEstimator:
    """RTT estimator for middlebox passive observation.

    The fundamental challenge: when the sender continuously sends data,
    the delay from the MOST RECENT data packet to an ACK is NOT the RTT —
    it's just the inter-packet gap (near zero). The ACK corresponds to
    a data packet sent ~1 RTT ago, not the most recent one.

    Strategy:
    1. Bootstrap from handshake RTT (always available)
    2. Refine using "gap-based" samples: when there's a PAUSE in data
       sending (> 50% of current RTT estimate), the next ACK after the
       pause is likely responding to data sent ~RTT ago. The gap→ACK
       delay then approximates RTT.
    3. Use sending pauses that occur after loss (cwnd halving) as RTT
       calibration points.
    """

    def __init__(self, initial_rtt):
        self.initial_rtt = initial_rtt
        self.current_rtt = initial_rtt
        self.min_rtt = initial_rtt
        self.samples = []
        self.alpha = 0.125

    def add_sample(self, timestamp, rtt_sample):
        """Add a gap-based RTT sample."""
        # Only accept samples in plausible range
        if rtt_sample < self.min_rtt * 0.3 or rtt_sample > self.initial_rtt * 5:
            return

        self.samples.append((timestamp, rtt_sample))
        if len(self.samples) > 100:
            self.samples = self.samples[-100:]

        self.min_rtt = min(self.min_rtt, rtt_sample)
        self.current_rtt = (1 - self.alpha) * self.current_rtt + self.alpha * rtt_sample

    @property
    def rtt(self):
        return self.current_rtt


def estimate_rtt_from_gaps(data_ts, ack_ts, initial_rtt):
    """Estimate RTT from gaps in data sending.

    When the sender pauses (e.g., waiting for ACKs, after loss), the
    gap between the last data packet and the next ACK gives an RTT-like
    measurement. These are the most reliable passive RTT samples.
    """
    if len(data_ts) < 2 or len(ack_ts) < 1:
        return initial_rtt

    # Find gaps in data sending (inter-packet time > threshold)
    gap_threshold = initial_rtt * 0.3  # at least 30% of estimated RTT
    inter_data = np.diff(data_ts)

    samples = []
    for i in range(len(inter_data)):
        if inter_data[i] > gap_threshold:
            # There's a gap after data_ts[i]. Find the first ACK after this gap.
            gap_end = data_ts[i + 1]  # next data packet
            gap_start = data_ts[i]    # last data before gap

            # Find ACKs that arrive during or just after the gap
            ack_idx = np.searchsorted(ack_ts, gap_start)
            while ack_idx < len(ack_ts) and ack_ts[ack_idx] < gap_end:
                delay = ack_ts[ack_idx] - gap_start
                if initial_rtt * 0.3 < delay < initial_rtt * 3:
                    samples.append(delay)
                ack_idx += 1

    if not samples:
        return initial_rtt

    return float(np.median(samples))


def estimate_cwnd_ack_clocking(packets, threshold, initial_rtt=None):
    """Estimate cwnd using ACK-clocking method.

    For each ACK arrival, look back over the preceding RTT window and
    sum all DATA bytes sent by the server.

    Uses handshake RTT with gap-based refinement for the window size.
    """
    if not packets:
        return []

    data_packets = []
    ack_packets = []

    for p in packets:
        if p.direction == "s2c" and p.udp_payload > threshold:
            data_packets.append((p.timestamp, p.udp_payload))
        elif p.direction == "c2s" and p.udp_payload <= threshold:
            ack_packets.append(p.timestamp)

    if not data_packets or not ack_packets:
        print("WARNING: No data or ACK packets found", file=sys.stderr)
        return []

    data_ts = np.array([d[0] for d in data_packets])
    data_sizes = np.array([d[1] for d in data_packets])
    ack_arr = np.array([t for t in ack_packets])

    if initial_rtt is None:
        initial_rtt = 0.050

    # Refine RTT from sending gaps
    gap_rtt = estimate_rtt_from_gaps(data_ts, ack_arr, initial_rtt)
    rtt = gap_rtt
    print(f"  Gap-based RTT: {gap_rtt*1000:.1f}ms (handshake: {initial_rtt*1000:.1f}ms)")

    estimates = []
    t0 = packets[0].timestamp

    for ack_time in ack_packets:
        # Sum data bytes in [ack_time - RTT, ack_time]
        window_start = ack_time - rtt
        mask = (data_ts >= window_start) & (data_ts <= ack_time)
        bytes_in_window = data_sizes[mask].sum()

        if bytes_in_window > 0:
            estimates.append((ack_time - t0, int(bytes_in_window)))

    return estimates


def estimate_cwnd_flight_counter(packets, threshold, initial_rtt=None):
    """Estimate cwnd using cumulative flight counter.

    Principle: bytes_in_flight = cumulative_data_sent - cumulative_data_acked
    At steady state, bytes_in_flight ≈ cwnd.

    We estimate "data acked" by assuming each ACK acknowledges data sent
    approximately one RTT ago. When we see an ACK, we count data bytes
    sent up to (ack_time - RTT) as acknowledged.

    This is more robust than window-based methods because it doesn't
    require precise RTT for each sample — it accumulates.
    """
    if not packets:
        return []

    data_list = []  # (timestamp, cumulative_bytes)
    ack_times = []

    cumulative = 0
    for p in packets:
        if p.direction == "s2c" and p.udp_payload > threshold:
            cumulative += p.udp_payload
            data_list.append((p.timestamp, cumulative))
        elif p.direction == "c2s" and p.udp_payload <= threshold:
            ack_times.append(p.timestamp)

    if not data_list or not ack_times:
        return []

    data_ts = np.array([d[0] for d in data_list])
    data_cum = np.array([d[1] for d in data_list])

    if initial_rtt is None:
        initial_rtt = 0.050

    ack_arr = np.array(ack_times)
    rtt = estimate_rtt_from_gaps(data_ts, ack_arr, initial_rtt)
    print(f"  Gap-based RTT: {rtt*1000:.1f}ms (handshake: {initial_rtt*1000:.1f}ms)")

    estimates = []
    t0 = packets[0].timestamp

    for ack_time in ack_times:
        # Total data sent up to now
        idx_now = np.searchsorted(data_ts, ack_time, side='right') - 1
        if idx_now < 0:
            continue
        total_sent = data_cum[idx_now]

        # Data that has been acked ≈ data sent up to (ack_time - RTT)
        ack_horizon = ack_time - rtt
        idx_acked = np.searchsorted(data_ts, ack_horizon, side='right') - 1
        if idx_acked < 0:
            acked = 0
        else:
            acked = data_cum[idx_acked]

        in_flight = total_sent - acked
        if in_flight > 0:
            estimates.append((ack_time - t0, int(in_flight)))

    return estimates


def estimate_cwnd_inter_ack(packets, threshold, initial_rtt=None):
    """Estimate cwnd from bytes between consecutive ACKs.

    Count DATA bytes between consecutive ACK arrivals, then scale
    to a full RTT if the inter-ACK gap is shorter than RTT.
    """
    data_packets = []
    ack_times = []

    for p in packets:
        if p.direction == "s2c" and p.udp_payload > threshold:
            data_packets.append((p.timestamp, p.udp_payload))
        elif p.direction == "c2s" and p.udp_payload <= threshold:
            ack_times.append(p.timestamp)

    if not data_packets or len(ack_times) < 2:
        return []

    data_ts = np.array([d[0] for d in data_packets])
    data_sizes = np.array([d[1] for d in data_packets])
    t0 = data_ts[0] if len(data_ts) > 0 else ack_times[0]

    # Group ACKs within 1ms as single ACK event
    ack_groups = []
    current_group = [ack_times[0]]
    for i in range(1, len(ack_times)):
        if ack_times[i] - ack_times[i - 1] < 0.001:
            current_group.append(ack_times[i])
        else:
            ack_groups.append(max(current_group))
            current_group = [ack_times[i]]
    ack_groups.append(max(current_group))

    if initial_rtt is None:
        initial_rtt = 0.050

    ack_arr = np.array(ack_groups)
    rtt = estimate_rtt_from_gaps(data_ts, ack_arr, initial_rtt)
    print(f"  Gap-based RTT: {rtt*1000:.1f}ms (handshake: {initial_rtt*1000:.1f}ms)")
    estimates = []

    for i in range(1, len(ack_groups)):
        prev_ack = ack_groups[i - 1]
        curr_ack = ack_groups[i]
        inter_ack = curr_ack - prev_ack

        if inter_ack <= 0:
            continue

        mask = (data_ts > prev_ack) & (data_ts <= curr_ack)
        bytes_between = data_sizes[mask].sum()

        if bytes_between > 0:
            # Scale: if inter_ack < RTT, this ACK covers a fraction of the window
            scale = rtt / inter_ack if inter_ack < rtt else 1.0
            estimated_cwnd = int(bytes_between * max(scale, 1.0))
            estimates.append((curr_ack - t0, estimated_cwnd))

    return estimates


def estimate_cwnd_rate_rtt(packets, threshold, initial_rtt=None):
    """Estimate cwnd = sending_rate × RTT over sliding windows.

    This approach is independent of ACK timing. It measures how many
    data bytes the server sends in each RTT-sized window, which directly
    corresponds to cwnd at steady state (the sender can only have cwnd
    bytes outstanding per RTT).

    Output one estimate per RTT window, sliding by RTT/4.
    """
    if not packets:
        return []

    data_list = []
    ack_times = []

    for p in packets:
        if p.direction == "s2c" and p.udp_payload > threshold:
            data_list.append((p.timestamp, p.udp_payload))
        elif p.direction == "c2s" and p.udp_payload <= threshold:
            ack_times.append(p.timestamp)

    if not data_list:
        return []

    data_ts = np.array([d[0] for d in data_list])
    data_sizes = np.array([d[1] for d in data_list])

    if initial_rtt is None:
        initial_rtt = 0.050

    # Use handshake RTT directly — the most reliable passive RTT source.
    # Gap-based refinement proved to underestimate RTT because sending
    # gaps are typically shorter than full RTT (e.g., loss recovery gaps).
    rtt = initial_rtt
    print(f"  Using handshake RTT: {rtt*1000:.1f}ms")

    estimates = []
    t0 = data_ts[0]
    t_end = data_ts[-1]

    step = max(rtt / 4, 0.005)
    t = t0 + rtt

    while t <= t_end:
        window_start = t - rtt
        mask = (data_ts >= window_start) & (data_ts < t)
        bytes_in_window = data_sizes[mask].sum()

        if bytes_in_window > 0:
            estimates.append((t - t0, int(bytes_in_window)))

        t += step

    return estimates


def smooth_estimates(estimates, window_size=5):
    """Apply moving median smoothing to reduce noise."""
    if len(estimates) <= window_size:
        return estimates

    times = [e[0] for e in estimates]
    values = [e[1] for e in estimates]

    smoothed = []
    half = window_size // 2
    for i in range(len(values)):
        start = max(0, i - half)
        end = min(len(values), i + half + 1)
        median_val = int(np.median(values[start:end]))
        smoothed.append((times[i], median_val))

    return smoothed


def write_csv(estimates, output_path, method_name="estimated_cwnd_bytes"):
    """Write estimates to CSV."""
    with open(output_path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["time_s", method_name])
        for time_s, cwnd in estimates:
            writer.writerow([f"{time_s:.6f}", cwnd])

    print(f"Wrote {len(estimates)} estimates to {output_path}")


def main():
    parser = argparse.ArgumentParser(description="Passive cwnd estimation from router pcap")
    parser.add_argument("pcap", help="Path to pcap file (captured on router)")
    parser.add_argument("--server-ip", default="192.168.57.10", help="Server IP address")
    parser.add_argument("--threshold", "-t", type=int, default=100,
                        help="ACK/data size threshold in bytes (UDP payload). Default: 100")
    parser.add_argument("--method", "-m",
                        choices=["ack_clock", "inter_ack", "flight_counter", "rate_rtt", "all"],
                        default="all", help="Estimation method. Default: all")
    parser.add_argument("--smooth", type=int, default=5,
                        help="Moving median window size for smoothing. 0 to disable. Default: 5")
    parser.add_argument("-o", "--output", default=None,
                        help="Output CSV base path (default: <pcap_dir>/<pcap_name>)")
    args = parser.parse_args()

    print(f"Reading {args.pcap}...")
    packets = parse_pcap(args.pcap, args.server_ip)
    print(f"  Parsed {len(packets)} packets")

    if not packets:
        print("ERROR: No packets found", file=sys.stderr)
        sys.exit(1)

    # Classify
    data_count = sum(1 for p in packets if p.direction == "s2c" and p.udp_payload > args.threshold)
    ack_count = sum(1 for p in packets if p.direction == "c2s" and p.udp_payload <= args.threshold)
    print(f"  DATA packets (s2c, >{args.threshold}B): {data_count}")
    print(f"  ACK packets  (c2s, ≤{args.threshold}B): {ack_count}")

    # Handshake RTT
    rtt = estimate_handshake_rtt(packets)
    if not rtt:
        print("  WARNING: Could not estimate handshake RTT, using 50ms default")
        rtt = 0.050

    output_base = args.output or args.pcap.rsplit(".", 1)[0]

    methods = {
        "ack_clock": ("ACK-clocking", estimate_cwnd_ack_clocking, "cwnd_ack_clock_bytes"),
        "flight_counter": ("Flight counter", estimate_cwnd_flight_counter, "cwnd_flight_bytes"),
        "inter_ack": ("Inter-ACK", estimate_cwnd_inter_ack, "cwnd_inter_ack_bytes"),
        "rate_rtt": ("Rate×RTT", estimate_cwnd_rate_rtt, "cwnd_rate_rtt_bytes"),
    }

    run_methods = methods.keys() if args.method == "all" else [args.method]

    for method_key in run_methods:
        label, fn, col_name = methods[method_key]
        print(f"\nRunning {label} estimator...")
        est = fn(packets, args.threshold, rtt)
        if args.smooth > 0 and est:
            est = smooth_estimates(est, args.smooth)
        out = f"{output_base}_cwnd_{method_key}.csv"
        write_csv(est, out, col_name)
        print(f"  Estimates: {len(est)}")
        if est:
            vals = [e[1] for e in est]
            print(f"  Range: {min(vals)} - {max(vals)} bytes")


if __name__ == "__main__":
    main()

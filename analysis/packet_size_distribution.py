#!/usr/bin/env python3
"""Step 0: Packet size distribution validation.

Reads a pcap captured on the router and plots packet size histograms
for each direction (server→client vs client→server) to validate the
bimodal distribution assumption needed for ACK identification.

Usage:
    python3 packet_size_distribution.py <pcap_file> [--server-ip 192.168.57.10]
"""

import argparse
import sys
from collections import defaultdict

import dpkt
import matplotlib.pyplot as plt
import numpy as np


def parse_pcap(pcap_path, server_ip):
    """Parse pcap and return packet sizes by direction."""
    sizes_s2c = []  # server -> client (data)
    sizes_c2s = []  # client -> server (ACKs)
    timestamps_s2c = []
    timestamps_c2s = []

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
            udp_payload_len = len(udp.data)

            if src_ip == server_ip:
                sizes_s2c.append(udp_payload_len)
                timestamps_s2c.append(ts)
            else:
                sizes_c2s.append(udp_payload_len)
                timestamps_c2s.append(ts)

    return {
        "s2c_sizes": np.array(sizes_s2c),
        "c2s_sizes": np.array(sizes_c2s),
        "s2c_ts": np.array(timestamps_s2c),
        "c2s_ts": np.array(timestamps_c2s),
    }


def find_threshold(c2s_sizes, s2c_sizes):
    """Suggest a size threshold separating ACKs from data packets.

    Heuristic: find the valley between the ACK peak and the data peak.
    """
    all_sizes = np.concatenate([c2s_sizes, s2c_sizes])
    if len(all_sizes) == 0:
        return 100  # fallback

    # Histogram with 1-byte bins
    max_size = int(all_sizes.max()) + 1
    bins = np.arange(0, min(max_size, 1500) + 1)
    hist, edges = np.histogram(all_sizes, bins=bins)

    # Find valley between two peaks: look for minimum in range [50, 500]
    search_start = 50
    search_end = min(500, len(hist))
    if search_end <= search_start:
        return 100

    valley_idx = search_start + np.argmin(hist[search_start:search_end])
    threshold = int(edges[valley_idx])

    return threshold


def plot_distribution(data, threshold, output_path):
    """Plot packet size histograms and save."""
    fig, axes = plt.subplots(2, 2, figsize=(14, 10))

    # Server -> Client histogram
    ax = axes[0, 0]
    if len(data["s2c_sizes"]) > 0:
        ax.hist(data["s2c_sizes"], bins=100, alpha=0.7, color="steelblue", edgecolor="black", linewidth=0.3)
        ax.axvline(x=threshold, color="red", linestyle="--", label=f"Threshold={threshold}B")
        ax.legend()
    ax.set_xlabel("UDP Payload Size (bytes)")
    ax.set_ylabel("Count")
    ax.set_title(f"Server → Client (N={len(data['s2c_sizes'])})")

    # Client -> Server histogram
    ax = axes[0, 1]
    if len(data["c2s_sizes"]) > 0:
        ax.hist(data["c2s_sizes"], bins=100, alpha=0.7, color="coral", edgecolor="black", linewidth=0.3)
        ax.axvline(x=threshold, color="red", linestyle="--", label=f"Threshold={threshold}B")
        ax.legend()
    ax.set_xlabel("UDP Payload Size (bytes)")
    ax.set_ylabel("Count")
    ax.set_title(f"Client → Server (N={len(data['c2s_sizes'])})")

    # Combined CDF
    ax = axes[1, 0]
    for sizes, label, color in [
        (data["s2c_sizes"], "Server→Client", "steelblue"),
        (data["c2s_sizes"], "Client→Server", "coral"),
    ]:
        if len(sizes) > 0:
            sorted_s = np.sort(sizes)
            cdf = np.arange(1, len(sorted_s) + 1) / len(sorted_s)
            ax.plot(sorted_s, cdf, label=label, color=color)
    ax.axvline(x=threshold, color="red", linestyle="--", label=f"Threshold={threshold}B")
    ax.legend()
    ax.set_xlabel("UDP Payload Size (bytes)")
    ax.set_ylabel("CDF")
    ax.set_title("Cumulative Distribution")

    # Size over time scatter
    ax = axes[1, 1]
    if len(data["s2c_ts"]) > 0:
        t0 = min(data["s2c_ts"][0], data["c2s_ts"][0]) if len(data["c2s_ts"]) > 0 else data["s2c_ts"][0]
        ax.scatter(data["s2c_ts"] - t0, data["s2c_sizes"], s=0.5, alpha=0.3, color="steelblue", label="S→C")
    if len(data["c2s_ts"]) > 0:
        t0 = min(data["s2c_ts"][0], data["c2s_ts"][0]) if len(data["s2c_ts"]) > 0 else data["c2s_ts"][0]
        ax.scatter(data["c2s_ts"] - t0, data["c2s_sizes"], s=0.5, alpha=0.3, color="coral", label="C→S")
    ax.axhline(y=threshold, color="red", linestyle="--", alpha=0.7)
    ax.legend()
    ax.set_xlabel("Time (s)")
    ax.set_ylabel("UDP Payload Size (bytes)")
    ax.set_title("Packet Size Over Time")

    plt.suptitle("QUIC Packet Size Distribution (Router View)", fontsize=14, fontweight="bold")
    plt.tight_layout()
    plt.savefig(output_path, dpi=150, bbox_inches="tight")
    print(f"Plot saved to {output_path}")
    plt.close()


def print_stats(data, threshold):
    """Print summary statistics."""
    print("\n=== Packet Size Distribution Statistics ===\n")

    for label, sizes in [("Server→Client", data["s2c_sizes"]), ("Client→Server", data["c2s_sizes"])]:
        if len(sizes) == 0:
            print(f"{label}: no packets")
            continue
        print(f"{label}:")
        print(f"  Count:  {len(sizes)}")
        print(f"  Min:    {sizes.min()} B")
        print(f"  Max:    {sizes.max()} B")
        print(f"  Mean:   {sizes.mean():.1f} B")
        print(f"  Median: {np.median(sizes):.0f} B")
        print(f"  P5:     {np.percentile(sizes, 5):.0f} B")
        print(f"  P95:    {np.percentile(sizes, 95):.0f} B")
        below = np.sum(sizes <= threshold)
        above = np.sum(sizes > threshold)
        print(f"  <= {threshold}B (ACK-like): {below} ({100*below/len(sizes):.1f}%)")
        print(f"  >  {threshold}B (data-like): {above} ({100*above/len(sizes):.1f}%)")
        print()

    print(f"Suggested ACK/Data threshold: {threshold} bytes")

    # Classification quality check
    c2s = data["c2s_sizes"]
    s2c = data["s2c_sizes"]
    if len(c2s) > 0 and len(s2c) > 0:
        # Most C→S should be below threshold (ACKs)
        c2s_ack_frac = np.sum(c2s <= threshold) / len(c2s)
        # Most S→C should be above threshold (data)
        s2c_data_frac = np.sum(s2c > threshold) / len(s2c)
        print(f"\nClassification quality:")
        print(f"  C→S classified as ACK: {100*c2s_ack_frac:.1f}% (want >90%)")
        print(f"  S→C classified as data: {100*s2c_data_frac:.1f}% (want >90%)")

        if c2s_ack_frac > 0.9 and s2c_data_frac > 0.9:
            print("  ✓ Good separation — ACK-clocking approach is viable")
        else:
            print("  ✗ Poor separation — ACK identification heuristic may be unreliable")


def main():
    parser = argparse.ArgumentParser(description="Analyze QUIC packet size distribution from pcap")
    parser.add_argument("pcap", help="Path to pcap file (captured on router)")
    parser.add_argument("--server-ip", default="192.168.57.10", help="Server IP address")
    parser.add_argument("--output", "-o", default=None, help="Output plot path (default: <pcap_dir>/size_distribution.png)")
    parser.add_argument("--threshold", "-t", type=int, default=None, help="Manual ACK/data threshold (auto-detect if omitted)")
    args = parser.parse_args()

    print(f"Reading {args.pcap}...")
    data = parse_pcap(args.pcap, args.server_ip)

    if len(data["s2c_sizes"]) == 0 and len(data["c2s_sizes"]) == 0:
        print("ERROR: No UDP packets found in pcap. Check filter or server IP.", file=sys.stderr)
        sys.exit(1)

    threshold = args.threshold if args.threshold else find_threshold(data["c2s_sizes"], data["s2c_sizes"])

    print_stats(data, threshold)

    output = args.output or args.pcap.rsplit(".", 1)[0] + "_size_distribution.png"
    plot_distribution(data, threshold, output)


if __name__ == "__main__":
    main()

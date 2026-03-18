#!/usr/bin/env python3
"""Aggregate results across multiple experiment runs.

For each run_XXX subdirectory:
  1. Parse qlog for ground truth
  2. Run cwnd estimator (Rate×RTT with handshake RTT)
  3. Compute per-run metrics
  4. Aggregate: mean ± 95% CI across all runs

Usage:
    python3 aggregate_results.py <experiment_dir> [--threshold 75] [--smooth 11]

Output:
    <experiment_dir>/aggregate_results.csv   — per-run metrics
    <experiment_dir>/aggregate_summary.txt   — mean ± CI summary
    <experiment_dir>/aggregate_plot.png      — box plots of metrics
"""

import argparse
import csv
import json
import os
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np
from scipy import stats

# Add parent dir for imports
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from estimator.qlog_parser import parse_qlog, find_qlog_files
from estimator.cwnd_estimator import (
    parse_pcap, estimate_handshake_rtt, smooth_estimates,
    estimate_cwnd_rate_rtt,
)
from analysis.validate_cwnd import read_ground_truth, align_timeseries, compute_metrics


def process_single_run(run_dir, server_ip, threshold, smooth_window):
    """Process one run: parse qlog, run estimator, compute metrics."""
    run_dir = Path(run_dir)

    # Find pcap
    pcap = run_dir / "router_s8.pcap"
    if not pcap.exists():
        return None

    # Find qlog
    qlogs = list(run_dir.glob("*.sqlog")) + list(run_dir.glob("*.qlog"))
    if not qlogs:
        return None

    # Parse qlog
    gt_records = []
    for qf in qlogs:
        gt_records.extend(parse_qlog(qf))
    if not gt_records:
        return None

    gt_times = np.array([r["time_ms"] / 1000.0 for r in gt_records])
    gt_cwnds = np.array([r["cwnd_bytes"] for r in gt_records])

    # Parse pcap and estimate
    packets = parse_pcap(str(pcap), server_ip)
    if not packets:
        return None

    rtt = estimate_handshake_rtt(packets)
    if rtt is None:
        rtt = 0.050

    est = estimate_cwnd_rate_rtt(packets, threshold, rtt)
    if smooth_window > 0 and est:
        est = smooth_estimates(est, smooth_window)

    if not est:
        return None

    est_times = np.array([e[0] for e in est])
    est_cwnds = np.array([e[1] for e in est])

    # Align and compute metrics
    aligned_t, aligned_truth, aligned_est = align_timeseries(
        gt_times, gt_cwnds, est_times, est_cwnds
    )

    if len(aligned_t) < 10:
        return None

    metrics = compute_metrics(aligned_truth, aligned_est)

    # Add extra info
    metrics["run"] = run_dir.name
    metrics["handshake_rtt_ms"] = rtt * 1000
    metrics["duration_s"] = gt_times[-1] - gt_times[0]
    metrics["gt_cwnd_mean"] = float(gt_cwnds.mean())
    metrics["gt_cwnd_max"] = float(gt_cwnds.max())
    metrics["n_aligned"] = len(aligned_t)

    # Phase-specific metrics
    if len(aligned_truth) > 50:
        diffs = np.diff(aligned_truth.astype(float))
        # Simple phase detection
        for phase_name, mask_fn in [
            ("slow_start", lambda d, v: d > v[:-1] * 0.3),
            ("congestion_avoidance", lambda d, v: (d >= 0) & (d <= v[:-1] * 0.3)),
            ("loss_recovery", lambda d, v: d < -1000),
        ]:
            phase_mask = np.zeros(len(aligned_truth), dtype=bool)
            pmask = mask_fn(diffs, aligned_truth)
            phase_mask[:-1] = pmask
            if phase_mask.sum() > 5:
                pm = compute_metrics(aligned_truth[phase_mask], aligned_est[phase_mask])
                metrics[f"{phase_name}_MRE"] = pm.get("MRE", float("nan"))
                metrics[f"{phase_name}_r"] = pm.get("pearson_r", float("nan"))

    return metrics


def aggregate_and_report(all_metrics, output_dir):
    """Compute aggregate statistics and generate reports."""
    output_dir = Path(output_dir)
    n = len(all_metrics)

    if n == 0:
        print("ERROR: No valid runs to aggregate")
        return

    # Write per-run CSV
    csv_path = output_dir / "aggregate_results.csv"
    fieldnames = sorted(all_metrics[0].keys())
    with open(csv_path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for m in all_metrics:
            writer.writerow({k: (f"{v:.6f}" if isinstance(v, float) else v)
                             for k, v in m.items()})
    print(f"Per-run results: {csv_path}")

    # Compute aggregates
    key_metrics = ["pearson_r", "MAE_bytes", "MRE", "median_RE", "RMSE_bytes"]
    phase_metrics = ["congestion_avoidance_MRE", "congestion_avoidance_r",
                     "loss_recovery_MRE", "loss_recovery_r"]

    summary_lines = []
    summary_lines.append(f"=== Aggregate Results ({n} runs) ===\n")

    agg = {}
    for key in key_metrics + phase_metrics + ["handshake_rtt_ms", "duration_s"]:
        values = [m[key] for m in all_metrics if key in m and not np.isnan(m.get(key, float("nan")))]
        if not values:
            continue
        arr = np.array(values)
        mean = arr.mean()
        std = arr.std(ddof=1) if len(arr) > 1 else 0
        ci95 = 1.96 * std / np.sqrt(len(arr)) if len(arr) > 1 else 0
        median = np.median(arr)

        agg[key] = {"mean": mean, "std": std, "ci95": ci95, "median": median,
                     "min": arr.min(), "max": arr.max(), "n": len(arr)}

        line = f"  {key:30s}: {mean:.4f} ± {ci95:.4f}  (median={median:.4f}, range=[{arr.min():.4f}, {arr.max():.4f}])"
        summary_lines.append(line)

    summary_text = "\n".join(summary_lines)
    print(summary_text)

    summary_path = output_dir / "aggregate_summary.txt"
    with open(summary_path, "w") as f:
        f.write(summary_text + "\n")
    print(f"\nSummary: {summary_path}")

    # Plot box plots
    fig, axes = plt.subplots(1, 4, figsize=(16, 5))

    plot_items = [
        ("pearson_r", "Pearson r", "steelblue"),
        ("MRE", "Mean Relative Error", "coral"),
        ("MAE_bytes", "MAE (bytes)", "seagreen"),
        ("handshake_rtt_ms", "Handshake RTT (ms)", "mediumpurple"),
    ]

    for ax, (key, label, color) in zip(axes, plot_items):
        values = [m[key] for m in all_metrics if key in m and not np.isnan(m.get(key, float("nan")))]
        if values:
            bp = ax.boxplot(values, patch_artist=True, widths=0.6)
            bp["boxes"][0].set_facecolor(color)
            bp["boxes"][0].set_alpha(0.6)
            ax.set_title(label)
            ax.set_ylabel(label)
            ax.tick_params(labelbottom=False)
            mean = np.mean(values)
            ci = 1.96 * np.std(values, ddof=1) / np.sqrt(len(values)) if len(values) > 1 else 0
            ax.axhline(y=mean, color="red", linestyle="--", alpha=0.5)
            ax.set_xlabel(f"mean={mean:.3f}±{ci:.3f}\nn={len(values)}")

    plt.suptitle(f"Aggregate Results ({n} runs)", fontsize=14, fontweight="bold")
    plt.tight_layout()
    plot_path = output_dir / "aggregate_plot.png"
    plt.savefig(plot_path, dpi=150, bbox_inches="tight")
    plt.close()
    print(f"Plot: {plot_path}")

    return agg


def main():
    parser = argparse.ArgumentParser(description="Aggregate cwnd estimation results")
    parser.add_argument("experiment_dir", help="Directory containing run_XXX subdirectories")
    parser.add_argument("--server-ip", default="192.168.57.10")
    parser.add_argument("--threshold", type=int, default=75)
    parser.add_argument("--smooth", type=int, default=11)
    args = parser.parse_args()

    exp_dir = Path(args.experiment_dir)
    run_dirs = sorted(exp_dir.glob("run_*"))

    if not run_dirs:
        print(f"ERROR: No run_* directories in {exp_dir}")
        sys.exit(1)

    print(f"Processing {len(run_dirs)} runs in {exp_dir}...\n")

    all_metrics = []
    for i, rd in enumerate(run_dirs):
        print(f"[{i+1}/{len(run_dirs)}] {rd.name}...", end=" ", flush=True)
        try:
            m = process_single_run(rd, args.server_ip, args.threshold, args.smooth)
            if m:
                print(f"r={m['pearson_r']:.3f} MAE={m['MAE_bytes']:.0f}B")
                all_metrics.append(m)
            else:
                print("SKIP (missing data)")
        except Exception as e:
            print(f"ERROR: {e}")

    print(f"\n{len(all_metrics)}/{len(run_dirs)} runs successful\n")
    aggregate_and_report(all_metrics, exp_dir)


if __name__ == "__main__":
    main()

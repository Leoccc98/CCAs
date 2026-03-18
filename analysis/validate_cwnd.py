#!/usr/bin/env python3
"""Validate estimated cwnd against ground truth from qlog.

Reads:
  - Ground truth CSV (from qlog_parser.py): time_ms, cwnd_bytes
  - Estimated CSV(s) (from cwnd_estimator.py): time_s, cwnd_*_bytes

Produces:
  - Time-series overlay plot
  - Error metrics (MAE, MRE, Pearson correlation)
  - Phase-specific analysis (slow start, congestion avoidance, loss recovery)

Usage:
    python3 validate_cwnd.py --truth ground_truth.csv --estimates est1.csv [est2.csv ...]
"""

import argparse
import csv
import sys

import matplotlib.pyplot as plt
import numpy as np
from scipy import stats


def read_ground_truth(path):
    """Read ground truth CSV from qlog_parser.py."""
    times = []
    cwnds = []
    with open(path, "r") as f:
        reader = csv.DictReader(f)
        for row in reader:
            times.append(float(row["time_ms"]) / 1000.0)  # convert to seconds
            cwnds.append(int(row["cwnd_bytes"]))
    return np.array(times), np.array(cwnds)


def read_estimates(path):
    """Read estimate CSV from cwnd_estimator.py."""
    times = []
    cwnds = []
    with open(path, "r") as f:
        reader = csv.DictReader(f)
        value_col = [c for c in reader.fieldnames if c != "time_s"][0]
        f.seek(0)
        reader = csv.DictReader(f)
        for row in reader:
            times.append(float(row["time_s"]))
            cwnds.append(int(row[value_col]))
    return np.array(times), np.array(cwnds), value_col


def align_timeseries(truth_t, truth_v, est_t, est_v):
    """Align estimate to ground truth timestamps via interpolation.

    Returns aligned arrays of same length.
    """
    # Normalize both to start at 0
    truth_t = truth_t - truth_t[0]
    est_t_norm = est_t - est_t[0] if len(est_t) > 0 else est_t

    # Find overlapping time range
    t_start = max(truth_t[0], est_t_norm[0]) if len(est_t_norm) > 0 else truth_t[0]
    t_end = min(truth_t[-1], est_t_norm[-1]) if len(est_t_norm) > 0 else truth_t[-1]

    if t_start >= t_end:
        print("WARNING: No overlapping time range between truth and estimate", file=sys.stderr)
        return np.array([]), np.array([]), np.array([])

    # Interpolate estimate onto ground truth timestamps
    mask = (truth_t >= t_start) & (truth_t <= t_end)
    aligned_t = truth_t[mask]
    aligned_truth = truth_v[mask]
    aligned_est = np.interp(aligned_t, est_t_norm, est_v)

    return aligned_t, aligned_truth, aligned_est.astype(int)


def compute_metrics(truth, estimate):
    """Compute error metrics between aligned truth and estimate."""
    if len(truth) == 0:
        return {}

    abs_error = np.abs(truth.astype(float) - estimate.astype(float))
    rel_error = abs_error / np.maximum(truth.astype(float), 1.0)

    metrics = {
        "MAE_bytes": float(np.mean(abs_error)),
        "MAE_packets": float(np.mean(abs_error)) / 1200.0,
        "MRE": float(np.mean(rel_error)),
        "median_RE": float(np.median(rel_error)),
        "RMSE_bytes": float(np.sqrt(np.mean(abs_error ** 2))),
    }

    # Pearson correlation
    if np.std(truth) > 0 and np.std(estimate) > 0:
        r, p_value = stats.pearsonr(truth.astype(float), estimate.astype(float))
        metrics["pearson_r"] = float(r)
        metrics["pearson_p"] = float(p_value)
    else:
        metrics["pearson_r"] = float("nan")
        metrics["pearson_p"] = float("nan")

    return metrics


def detect_phases(truth_t, truth_v):
    """Detect congestion control phases from ground truth cwnd.

    Returns dict of phase_name -> (start_time, end_time) list.
    Phases: slow_start, congestion_avoidance, loss_recovery
    """
    phases = {"slow_start": [], "congestion_avoidance": [], "loss_recovery": []}

    if len(truth_v) < 10:
        return phases

    # Compute cwnd changes
    diffs = np.diff(truth_v.astype(float))

    # Slow start: cwnd roughly doubles each RTT (large positive jumps)
    # Congestion avoidance: cwnd increases slowly (small positive increments)
    # Loss recovery: cwnd drops sharply

    phase_labels = []
    for i, d in enumerate(diffs):
        if d < -1000:  # sharp drop > 1KB
            phase_labels.append("loss_recovery")
        elif d > truth_v[i] * 0.3:  # increase > 30% of current
            phase_labels.append("slow_start")
        else:
            phase_labels.append("congestion_avoidance")

    # Group consecutive same-phase labels into ranges
    if not phase_labels:
        return phases

    current_phase = phase_labels[0]
    start_idx = 0
    for i in range(1, len(phase_labels)):
        if phase_labels[i] != current_phase:
            phases[current_phase].append((truth_t[start_idx], truth_t[i]))
            current_phase = phase_labels[i]
            start_idx = i
    phases[current_phase].append((truth_t[start_idx], truth_t[len(phase_labels)]))

    return phases


def plot_validation(truth_t, truth_v, estimates_data, phases, output_path):
    """Plot time-series overlay and error analysis."""
    n_estimates = len(estimates_data)
    fig, axes = plt.subplots(2 + n_estimates, 1, figsize=(14, 4 * (2 + n_estimates)),
                             gridspec_kw={"height_ratios": [3] + [1] * n_estimates + [2]})

    colors = ["#e74c3c", "#2ecc71", "#3498db", "#9b59b6"]

    # Top plot: cwnd overlay
    ax = axes[0]
    ax.plot(truth_t - truth_t[0], truth_v / 1000, "k-", linewidth=1.5, alpha=0.8, label="Ground Truth (qlog)")

    for i, (est_name, est_t, est_v, aligned_t, aligned_truth, aligned_est) in enumerate(estimates_data):
        color = colors[i % len(colors)]
        ax.plot(est_t, est_v / 1000, color=color, linewidth=0.8, alpha=0.6, label=f"Estimate: {est_name}")

    # Shade phases
    phase_colors = {"slow_start": "#fff3cd", "loss_recovery": "#f8d7da", "congestion_avoidance": "#d4edda"}
    for phase_name, ranges in phases.items():
        for start, end in ranges:
            ax.axvspan(start - truth_t[0], end - truth_t[0],
                       alpha=0.15, color=phase_colors.get(phase_name, "#eeeeee"))

    ax.set_ylabel("cwnd (KB)")
    ax.set_title("Congestion Window: Estimate vs Ground Truth")
    ax.legend(loc="upper left")
    ax.grid(True, alpha=0.3)

    # Middle plots: error per estimate
    for i, (est_name, est_t, est_v, aligned_t, aligned_truth, aligned_est) in enumerate(estimates_data):
        ax = axes[1 + i]
        if len(aligned_t) > 0:
            error = (aligned_est.astype(float) - aligned_truth.astype(float)) / 1000
            ax.fill_between(aligned_t, error, alpha=0.4, color=colors[i % len(colors)])
            ax.axhline(y=0, color="black", linewidth=0.5)
        ax.set_ylabel("Error (KB)")
        ax.set_title(f"Error: {est_name}")
        ax.grid(True, alpha=0.3)

    # Bottom plot: relative error CDF
    ax = axes[-1]
    for i, (est_name, est_t, est_v, aligned_t, aligned_truth, aligned_est) in enumerate(estimates_data):
        if len(aligned_truth) > 0:
            rel_err = np.abs(aligned_est.astype(float) - aligned_truth.astype(float)) / np.maximum(aligned_truth.astype(float), 1.0)
            sorted_err = np.sort(rel_err)
            cdf = np.arange(1, len(sorted_err) + 1) / len(sorted_err)
            ax.plot(sorted_err * 100, cdf, color=colors[i % len(colors)], label=est_name)
    ax.set_xlabel("Relative Error (%)")
    ax.set_ylabel("CDF")
    ax.set_title("Relative Error CDF")
    ax.set_xlim(0, 200)
    ax.legend()
    ax.grid(True, alpha=0.3)

    plt.tight_layout()
    plt.savefig(output_path, dpi=150, bbox_inches="tight")
    print(f"Validation plot saved to {output_path}")
    plt.close()


def main():
    parser = argparse.ArgumentParser(description="Validate cwnd estimates against ground truth")
    parser.add_argument("--truth", required=True, help="Ground truth CSV (from qlog_parser.py)")
    parser.add_argument("--estimates", nargs="+", required=True, help="Estimate CSV(s) (from cwnd_estimator.py)")
    parser.add_argument("-o", "--output", default="cwnd_validation.png", help="Output plot path")
    args = parser.parse_args()

    print(f"Reading ground truth from {args.truth}...")
    truth_t, truth_v = read_ground_truth(args.truth)
    print(f"  {len(truth_t)} samples, duration {truth_t[-1]-truth_t[0]:.1f}s")
    print(f"  cwnd range: {truth_v.min()/1000:.1f} - {truth_v.max()/1000:.1f} KB")

    phases = detect_phases(truth_t, truth_v)
    for phase, ranges in phases.items():
        if ranges:
            total_time = sum(e - s for s, e in ranges)
            print(f"  Phase '{phase}': {len(ranges)} intervals, {total_time:.2f}s total")

    estimates_data = []
    for est_path in args.estimates:
        print(f"\nReading estimate from {est_path}...")
        est_t, est_v, est_name = read_estimates(est_path)
        print(f"  {len(est_t)} samples")

        aligned_t, aligned_truth, aligned_est = align_timeseries(truth_t, truth_v, est_t, est_v)
        print(f"  Aligned: {len(aligned_t)} overlapping points")

        metrics = compute_metrics(aligned_truth, aligned_est)
        if metrics:
            print(f"\n  === Metrics: {est_name} ===")
            print(f"  MAE:          {metrics['MAE_bytes']:.0f} bytes ({metrics['MAE_packets']:.1f} packets)")
            print(f"  RMSE:         {metrics['RMSE_bytes']:.0f} bytes")
            print(f"  Mean Rel Err: {metrics['MRE']*100:.1f}%")
            print(f"  Med  Rel Err: {metrics['median_RE']*100:.1f}%")
            print(f"  Pearson r:    {metrics['pearson_r']:.4f} (p={metrics['pearson_p']:.2e})")

            # Phase-specific metrics
            for phase, ranges in phases.items():
                if not ranges:
                    continue
                phase_mask = np.zeros(len(aligned_t), dtype=bool)
                for s, e in ranges:
                    phase_mask |= (aligned_t >= (s - truth_t[0])) & (aligned_t <= (e - truth_t[0]))
                if phase_mask.sum() > 5:
                    phase_metrics = compute_metrics(aligned_truth[phase_mask], aligned_est[phase_mask])
                    print(f"  {phase}: MRE={phase_metrics['MRE']*100:.1f}%, r={phase_metrics['pearson_r']:.3f}")

        estimates_data.append((est_name, est_t, est_v, aligned_t, aligned_truth, aligned_est))

    plot_validation(truth_t, truth_v, estimates_data, phases, args.output)


if __name__ == "__main__":
    main()

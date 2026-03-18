#!/usr/bin/env python3
"""Summarize sensitivity analysis results across multiple configurations.

Expects directory structure:
    experiments/phase2_sensitivity_<label>/run_XXX/{router_s8.pcap, *.sqlog}

Produces a comparison table and plot across configurations.

Usage:
    python3 sensitivity_summary.py <experiments_dir> [--prefix phase2_sensitivity]
"""

import argparse
import json
import sys
from pathlib import Path

import matplotlib.pyplot as plt
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from analysis.aggregate_results import process_single_run


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("experiments_dir", help="Parent dir containing experiment subdirs")
    parser.add_argument("--prefix", default="phase2_sensitivity", help="Experiment name prefix")
    parser.add_argument("--threshold", type=int, default=75)
    parser.add_argument("--smooth", type=int, default=11)
    args = parser.parse_args()

    exp_root = Path(args.experiments_dir)
    config_dirs = sorted(exp_root.glob(f"{args.prefix}_*"))

    if not config_dirs:
        print(f"No directories matching {args.prefix}_* in {exp_root}")
        sys.exit(1)

    print(f"Found {len(config_dirs)} configurations\n")

    all_configs = []

    for cdir in config_dirs:
        label = cdir.name.replace(f"{args.prefix}_", "")

        # Read config
        cfg_file = cdir / "config.json"
        cfg = {}
        if cfg_file.exists():
            with open(cfg_file) as f:
                cfg = json.load(f)

        run_dirs = sorted(cdir.glob("run_*"))
        metrics_list = []

        for rd in run_dirs:
            try:
                m = process_single_run(rd, "192.168.57.10", args.threshold, args.smooth)
                if m:
                    metrics_list.append(m)
            except Exception as e:
                print(f"  {rd.name}: ERROR {e}")

        if not metrics_list:
            print(f"  {label}: no valid runs")
            continue

        # Aggregate
        r_vals = [m["pearson_r"] for m in metrics_list]
        mae_vals = [m["MAE_bytes"] for m in metrics_list]
        mre_vals = [m["MRE"] for m in metrics_list]
        ca_r_vals = [m.get("congestion_avoidance_r", float("nan")) for m in metrics_list]
        lr_r_vals = [m.get("loss_recovery_r", float("nan")) for m in metrics_list]
        rtt_vals = [m["handshake_rtt_ms"] for m in metrics_list]

        summary = {
            "label": label,
            "delay": cfg.get("delay", "?"),
            "loss": cfg.get("loss", "?"),
            "n": len(metrics_list),
            "r_mean": np.mean(r_vals),
            "r_std": np.std(r_vals, ddof=1) if len(r_vals) > 1 else 0,
            "mae_mean": np.mean(mae_vals),
            "mre_mean": np.mean(mre_vals),
            "ca_r_mean": np.nanmean(ca_r_vals),
            "lr_r_mean": np.nanmean(lr_r_vals),
            "rtt_mean": np.mean(rtt_vals),
        }
        all_configs.append(summary)
        print(f"  {label}: n={summary['n']}, r={summary['r_mean']:.3f}±{summary['r_std']:.3f}, "
              f"MAE={summary['mae_mean']:.0f}B, RTT={summary['rtt_mean']:.1f}ms")

    if not all_configs:
        print("No valid configurations")
        return

    # Print table
    print("\n" + "=" * 90)
    print(f"{'Config':<18} {'Delay':<28} {'Loss':<14} {'n':>2} {'r':>8} {'MAE(B)':>8} {'MRE':>8} {'CA_r':>8} {'LR_r':>8}")
    print("-" * 90)
    for c in all_configs:
        print(f"{c['label']:<18} {c['delay']:<28} {c['loss']:<14} {c['n']:>2} "
              f"{c['r_mean']:>8.3f} {c['mae_mean']:>8.0f} {c['mre_mean']:>8.3f} "
              f"{c['ca_r_mean']:>8.3f} {c['lr_r_mean']:>8.3f}")
    print("=" * 90)

    # Plot
    fig, axes = plt.subplots(1, 3, figsize=(15, 5))
    labels = [c["label"] for c in all_configs]
    x = np.arange(len(labels))

    # Pearson r
    ax = axes[0]
    vals = [c["r_mean"] for c in all_configs]
    errs = [c["r_std"] for c in all_configs]
    ax.bar(x, vals, yerr=errs, capsize=4, color="steelblue", alpha=0.7)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=45, ha="right", fontsize=8)
    ax.set_ylabel("Pearson r")
    ax.set_title("Correlation by Configuration")
    ax.set_ylim(0, 1)
    ax.grid(axis="y", alpha=0.3)

    # MAE
    ax = axes[1]
    vals = [c["mae_mean"] / 1000 for c in all_configs]
    ax.bar(x, vals, color="coral", alpha=0.7)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=45, ha="right", fontsize=8)
    ax.set_ylabel("MAE (KB)")
    ax.set_title("Mean Absolute Error by Configuration")
    ax.grid(axis="y", alpha=0.3)

    # Phase r
    ax = axes[2]
    ca = [c["ca_r_mean"] for c in all_configs]
    lr = [c["lr_r_mean"] for c in all_configs]
    w = 0.35
    ax.bar(x - w / 2, ca, w, label="Congestion Avoidance", color="seagreen", alpha=0.7)
    ax.bar(x + w / 2, lr, w, label="Loss Recovery", color="mediumpurple", alpha=0.7)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=45, ha="right", fontsize=8)
    ax.set_ylabel("Pearson r")
    ax.set_title("Phase-specific Correlation")
    ax.set_ylim(0, 1)
    ax.legend(fontsize=8)
    ax.grid(axis="y", alpha=0.3)

    plt.suptitle("Sensitivity Analysis: cwnd Estimation Across Network Conditions", fontweight="bold")
    plt.tight_layout()
    out = exp_root / "sensitivity_plot.png"
    plt.savefig(out, dpi=150, bbox_inches="tight")
    plt.close()
    print(f"\nPlot saved: {out}")

    # Save summary table
    out_txt = exp_root / "sensitivity_summary.txt"
    with open(out_txt, "w") as f:
        f.write(f"Sensitivity Analysis Summary ({len(all_configs)} configurations)\n\n")
        f.write(f"{'Config':<18} {'Delay':<28} {'Loss':<14} {'n':>2} {'r':>8} {'MAE(B)':>8} {'MRE':>8} {'CA_r':>8} {'LR_r':>8}\n")
        for c in all_configs:
            f.write(f"{c['label']:<18} {c['delay']:<28} {c['loss']:<14} {c['n']:>2} "
                    f"{c['r_mean']:>8.3f} {c['mae_mean']:>8.0f} {c['mre_mean']:>8.3f} "
                    f"{c['ca_r_mean']:>8.3f} {c['lr_r_mean']:>8.3f}\n")
    print(f"Summary: {out_txt}")


if __name__ == "__main__":
    main()

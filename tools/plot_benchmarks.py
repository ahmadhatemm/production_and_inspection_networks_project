#!/usr/bin/env python3
"""MCT 431 — Milestone 2 Benchmark Comparison Plotter (Person 2 / Yousef).

Reads a benchmark CSV exported from the Operator HMI ("Export Benchmark CSV")
or produced by automated test scripts, prints a Markdown summary table, and
saves a publication-ready comparison chart.

Usage:
    python tools/plot_benchmarks.py tools/sample_benchmark.csv
    python tools/plot_benchmarks.py path/to/mct431_benchmark.csv --out m2_benchmark_comparison.png
"""
from __future__ import annotations

import argparse
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pandas as pd


REQUIRED_COLUMNS = {
    "transport",
    "avg_latency_ms",
    "max_latency_ms",
    "jitter_ms",
    "throughput_pps",
}


def add_bar_labels(ax, fmt: str = "{:.1f}") -> None:
    for container in ax.containers:
        labels = [fmt.format(v) if v > 0 else "0" for v in container.datavalues]
        ax.bar_label(container, labels=labels, padding=3, fontsize=8)


def print_markdown_summary(df: pd.DataFrame) -> None:
    agg = df.groupby("transport", sort=False).agg(
        runs=("avg_latency_ms", "count"),
        avg_latency_ms=("avg_latency_ms", "mean"),
        max_latency_ms=("max_latency_ms", "mean"),
        jitter_ms=("jitter_ms", "mean"),
        throughput_pps=("throughput_pps", "mean"),
        retries=("retries", "sum") if "retries" in df.columns else ("avg_latency_ms", lambda s: 0),
        dropped=("dropped", "sum") if "dropped" in df.columns else ("avg_latency_ms", lambda s: 0),
    )

    print("\n### Benchmark Summary Table (Mean Across Runs)\n")
    print("| Transport | Runs | Avg Latency (ms) | Max Latency (ms) | Jitter (ms) | Throughput (pps) | Total Retries | Total Dropped |")
    print("| :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |")
    for transport, row in agg.iterrows():
        print(
            f"| {transport} | {int(row['runs'])} | {row['avg_latency_ms']:.2f} | "
            f"{row['max_latency_ms']:.2f} | {row['jitter_ms']:.2f} | "
            f"{row['throughput_pps']:.2f} | {int(row['retries'])} | {int(row['dropped'])} |"
        )
    print()


def plot_benchmarks(csv_path: str, out_path: str) -> None:
    df = pd.read_csv(csv_path)
    missing = REQUIRED_COLUMNS - set(df.columns)
    if missing:
        raise ValueError(f"CSV is missing required columns: {', '.join(sorted(missing))}")

    df["transport"] = df["transport"].astype(str).str.strip().str.upper()
    if "retries" not in df.columns:
        df["retries"] = 0
    if "dropped" not in df.columns:
        df["dropped"] = 0

    print_markdown_summary(df)

    mean_metrics = df.groupby("transport", sort=False)[
        ["avg_latency_ms", "max_latency_ms", "jitter_ms", "throughput_pps"]
    ].mean()
    reliability = df.groupby("transport", sort=False)[["retries", "dropped"]].sum()

    fig, axes = plt.subplots(1, 3, figsize=(15, 4.8))
    fig.suptitle(
        "MCT 431 — Milestone 2 Transport Benchmark Comparison",
        fontsize=13,
        fontweight="bold",
    )

    # Panel 1: Latency & Jitter
    lat_df = mean_metrics[["avg_latency_ms", "max_latency_ms", "jitter_ms"]].rename(
        columns={
            "avg_latency_ms": "Avg Latency",
            "max_latency_ms": "Max Latency",
            "jitter_ms": "Jitter",
        }
    )
    lat_df.plot(kind="bar", ax=axes[0], rot=0, color=["#0ea5e9", "#6366f1", "#f59e0b"])
    axes[0].set_title("Latency & Jitter (Lower is Better)")
    axes[0].set_xlabel("")
    axes[0].set_ylabel("Time (ms)")
    axes[0].grid(axis="y", linestyle="--", alpha=0.45)
    axes[0].legend(frameon=False, fontsize=8.5)
    add_bar_labels(axes[0], "{:.1f}")

    # Panel 2: Throughput
    mean_metrics[["throughput_pps"]].plot(
        kind="bar", ax=axes[1], rot=0, color=["#10b981"], legend=False
    )
    axes[1].set_title("Throughput (Higher is Better)")
    axes[1].set_xlabel("")
    axes[1].set_ylabel("Parts / Second (pps)")
    axes[1].grid(axis="y", linestyle="--", alpha=0.45)
    add_bar_labels(axes[1], "{:.2f}")

    # Panel 3: Retries & Dropped
    rel_df = reliability.rename(columns={"retries": "Retries", "dropped": "Dropped"})
    rel_df.plot(kind="bar", ax=axes[2], rot=0, color=["#f59e0b", "#ef4444"])
    axes[2].set_title("Total Retries & Dropped (Lower is Better)")
    axes[2].set_xlabel("")
    axes[2].set_ylabel("Count")
    axes[2].grid(axis="y", linestyle="--", alpha=0.45)
    axes[2].legend(frameon=False, fontsize=8.5)
    add_bar_labels(axes[2], "{:.0f}")

    for ax in axes:
        ax.margins(y=0.18)

    plt.tight_layout(rect=[0, 0, 1, 0.94])
    out_dir = os.path.dirname(os.path.abspath(out_path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    plt.savefig(out_path, dpi=220)
    plt.close(fig)
    print(f"Saved chart to {out_path}")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Plot MCT 431 Milestone 2 benchmark CSV logs.")
    parser.add_argument("csv_file", help="Path to exported benchmark CSV file")
    parser.add_argument(
        "--out",
        default="m2_benchmark_comparison.png",
        help="Output PNG image path (default: m2_benchmark_comparison.png)",
    )
    args = parser.parse_args(argv)

    if not os.path.isfile(args.csv_file):
        print(f"Error: file not found: {args.csv_file}", file=sys.stderr)
        return 1

    plot_benchmarks(args.csv_file, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())

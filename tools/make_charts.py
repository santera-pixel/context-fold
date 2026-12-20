#!/usr/bin/env python3
"""Draw the with/without-fold charts from the CSV sheets written by session_report.py.

Usage:  python tools/make_charts.py docs/data docs/images

Needs matplotlib (pip install matplotlib). Reads model-calls.csv, folds.csv and
summary.csv; writes four PNGs used in README.md and docs/BENCHMARKS.md.
"""
import csv
import pathlib
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

ACTUAL = "#2563eb"
NOFOLD = "#ea580c"
FOLD = "#d97706"
MUTED = "#6b7280"
GRID = "#e5e7eb"
WINDOW = 256000


def read(path):
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def style(ax, title, ylabel, xlabel):
    ax.set_title(title, loc="left", fontsize=12, fontweight="bold", color="#111827")
    ax.set_ylabel(ylabel, color="#374151")
    ax.set_xlabel(xlabel, color="#374151")
    ax.grid(True, color=GRID, linewidth=0.8)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#9ca3af")
    ax.tick_params(colors="#374151", labelsize=9)


def main(argv):
    data, out = pathlib.Path(argv[1]), pathlib.Path(argv[2])
    out.mkdir(parents=True, exist_ok=True)
    calls = read(data / "model-calls.csv")
    folds = read(data / "folds.csv")
    summary = {r["metric"]: r["value"] for r in read(data / "summary.csv")}
    n = [int(r["call"]) for r in calls]
    actual = [int(r["input"]) / 1000.0 for r in calls]
    without = [int(r["est_input_without_fold"]) / 1000.0 for r in calls]
    hit = [float(r["hit_pct"]) for r in calls]
    cost = [float(r["cost_usd"]) for r in calls]
    cwo = [float(r["est_cost_without_fold_usd"]) for r in calls]
    fold_calls = []
    for f in folds:
        before = [int(r["folds_done"]) for r in calls]
        stamp = f["at"].replace("T", " ").replace("Z", "")
        del before, stamp
    # fold markers: the first call after each fold is the one that paid the cache miss
    marks = sorted({int(r["call"]) for r in calls if int(r["folds_done"]) > 0})
    seen, fold_at = set(), []
    for r in calls:
        k = int(r["folds_done"])
        if k and k not in seen:
            seen.add(k)
            fold_at.append(int(r["call"]))
    del marks, fold_calls

    # 1. context size per call
    fig, ax = plt.subplots(figsize=(11, 5), dpi=150)
    ax.plot(n, without, color=NOFOLD, linewidth=1.8, linestyle="--",
            label="Without folding (estimated: folded text would still be in context)")
    ax.plot(n, actual, color=ACTUAL, linewidth=1.9, label="With Context Fold (measured)")
    ax.axhline(WINDOW / 1000.0, color=MUTED, linewidth=1, linestyle=":")
    ax.text(n[-1], WINDOW / 1000.0 + 45, "256K context window", ha="right", fontsize=9, color=MUTED)
    ax.scatter(fold_at, [actual[i - 1] for i in fold_at], s=14, color=FOLD, zorder=5,
               label="Fold (%d)" % len(fold_at))
    ax.annotate("%sK tokens at the last call" % format(int(without[-1]), ","),
                xy=(n[-1], without[-1]), xytext=(-10, -28), textcoords="offset points",
                ha="right", fontsize=9, color=NOFOLD, fontweight="bold")
    ax.annotate("%sK measured" % format(int(actual[-1]), ","),
                xy=(n[-1], actual[-1]), xytext=(-10, 14), textcoords="offset points",
                ha="right", fontsize=9, color=ACTUAL, fontweight="bold")
    ax.set_ylim(0, max(without) * 1.08)
    ax.yaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: format(int(v), ",")))
    style(ax, "Context sent on every model call: with and without Context Fold (live session, %s calls, %s h)"
          % (summary["model_calls"], summary["span_hours"]), "input tokens per call (thousands)", "model call")
    ax.legend(loc="upper left", frameon=False, fontsize=9)
    fig.tight_layout()
    fig.savefig(out / "context-with-vs-without.png")
    plt.close(fig)

    # 2. cache hit per call
    fig, ax = plt.subplots(figsize=(11, 4.2), dpi=150)
    ax.plot(n, hit, color=ACTUAL, linewidth=1.4, label="Cache hit (cached / input)")
    ax.scatter(fold_at, [hit[i - 1] for i in fold_at], s=16, color=FOLD, zorder=5,
               label="Call right after a fold")
    ax.axhline(float(summary["mean_cache_hit_pct"]), color=MUTED, linewidth=1, linestyle=":")
    ax.text(n[-1], float(summary["mean_cache_hit_pct"]) + 3, "mean %s%%" % summary["mean_cache_hit_pct"],
            ha="right", fontsize=9, color=MUTED)
    ax.set_ylim(0, 104)
    style(ax, "Prompt-cache hit rate per model call", "cache hit %", "model call")
    ax.legend(loc="lower right", frameon=False, fontsize=9)
    fig.tight_layout()
    fig.savefig(out / "cache-hit-per-call.png")
    plt.close(fig)

    # 3. savings bars
    raw = int(summary["raw_tokens_folded"]) / 1000.0
    dig = int(summary["digest_tokens_written_est"]) / 1000.0
    last_with = int(summary["input_tokens_last_call_with_fold"]) / 1000.0
    last_without = int(summary["input_tokens_last_call_without_fold_est"]) / 1000.0
    comp = raw * 0.10
    labels = ["Raw text that passed through\nand was folded", "Digest + fold index written\nby the model (estimated)",
              "Context at the last call,\nwithout folding (estimated)", "Context at the last call,\nwith Context Fold (measured)",
              "FreeHand compaction estimate\n(10% kept per fold, rough)"]
    vals = [raw, dig, last_without, last_with, comp]
    cols = [NOFOLD, FOLD, NOFOLD, ACTUAL, MUTED]
    fig, ax = plt.subplots(figsize=(11, 4.6), dpi=150)
    bars = ax.barh(labels[::-1], vals[::-1], color=cols[::-1], height=0.62)
    for b, v in zip(bars, vals[::-1]):
        ax.text(b.get_width() * 1.01 + max(vals) * 0.005, b.get_y() + b.get_height() / 2,
                "%sK tok" % format(int(round(v)), ","), va="center", fontsize=9, color="#111827")
    ax.set_xlim(0, max(vals) * 1.16)
    ax.xaxis.set_major_formatter(matplotlib.ticker.FuncFormatter(lambda v, _: format(int(v), ",")))
    style(ax, "Tokens folded away, tokens written, and what stayed in the context", "thousands of tokens", "")
    ax.grid(True, axis="x", color=GRID, linewidth=0.8)
    ax.grid(False, axis="y")
    fig.tight_layout()
    fig.savefig(out / "savings.png")
    plt.close(fig)

    # 4. cumulative cost
    cum, cum_wo, run, run_wo = [], [], 0.0, 0.0
    for c, w in zip(cost, cwo):
        run += c
        run_wo += w
        cum.append(run)
        cum_wo.append(run_wo)
    fig, ax = plt.subplots(figsize=(11, 4.2), dpi=150)
    ax.plot(n, cum_wo, color=NOFOLD, linewidth=1.8, linestyle="--", label="Without folding (estimated)")
    ax.plot(n, cum, color=ACTUAL, linewidth=1.9, label="With Context Fold (measured)")
    ax.annotate("$%.2f" % cum[-1], xy=(n[-1], cum[-1]), xytext=(-8, 8), textcoords="offset points",
                ha="right", fontsize=9, color=ACTUAL, fontweight="bold")
    ax.annotate("$%.2f" % cum_wo[-1], xy=(n[-1], cum_wo[-1]), xytext=(-8, -14), textcoords="offset points",
                ha="right", fontsize=9, color=NOFOLD, fontweight="bold")
    ax.set_ylim(0, cum_wo[-1] * 1.12)
    style(ax, "Cumulative model cost (extra prefix tokens priced at the fitted cached-input rate)",
          "USD", "model call")
    ax.legend(loc="upper left", frameon=False, fontsize=9)
    fig.tight_layout()
    fig.savefig(out / "cost-with-vs-without.png")
    plt.close(fig)
    print("wrote 4 charts to", out)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))

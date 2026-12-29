"""M11.4 Benchmark statistics, pre-registered decision rule, and CLI (`kernel.m11.tools.bench`).

Usage (offline analysis / replay of collected benchmark run):
  python3 -B -m kernel.m11.tools.bench --repeats 10 --out runs/m11-bench-001
"""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path
import statistics
import sys
import time

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from kernel.m11.tools.collector import atomic_save
from device import require

# Pre-registered M11.4 benchmark contract (frozen BEFORE seeing any measured numbers!)
PRIMARY_WORKLOAD = "mixed_workflow"
MIN_USEFUL_GAIN_PCT = 20.0
MIN_REPEATS = 10

CONDITIONS = (
    "fuse_v1_uncached",
    "native_uncached",
    "native_cached",
    "fuse_v1_cached_diagnostic",
    "ext4_reference",
)

WORKLOADS = (
    "startup_mount_unmount",
    "cold_read_4k",
    "warm_read_4k",
    "repeated_stat_and_absent_lookup",
    "create_1k",
    "read_60k",
    "small_update_fsync",
    "complete_listing",
    "mixed_workflow",
)


def percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    xs = sorted(values)
    k = (len(xs) - 1) * (pct / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return float(xs[int(k)])
    return float(xs[f] * (c - k) + xs[c] * (k - f))


def summarize_samples(samples: list[dict]) -> dict:
    """Aggregate raw per-repetition benchmark samples into p50, p95, mean, stdev, CPU, ctx switches, I/O bytes."""
    by_cond_wk: dict[str, dict[str, list[dict]]] = {}
    for row in samples:
        c = row["condition"]
        w = row["workload"]
        by_cond_wk.setdefault(c, {}).setdefault(w, []).append(row)

    summary: dict[str, dict[str, dict]] = {}
    for cond, wmap in sorted(by_cond_wk.items()):
        summary[cond] = {}
        for wk, rows in sorted(wmap.items()):
            ms = [float(r["elapsed_ms"]) for r in rows]
            cpu_ms = [float(r.get("cpu_user_ms", 0.0)) + float(r.get("cpu_sys_ms", 0.0)) for r in rows]
            csw = [int(r.get("voluntary_csw", 0)) + int(r.get("involuntary_csw", 0)) for r in rows]
            dev_bytes = [int(r.get("device_read_bytes", 0)) + int(r.get("device_write_bytes", 0)) for r in rows]
            trace_bytes = [int(r.get("trace_bytes", 0)) for r in rows]
            seal_ms = [float(r["seal_ms"]) for r in rows if r.get("seal_ms") is not None]
            merge_ms = [float(r["merge_ms"]) for r in rows if r.get("merge_ms") is not None]
            mount_ms = [float(r["mount_ms"]) for r in rows if r.get("mount_ms") is not None]
            ops_cnt = [int(r.get("ops_count", 1)) for r in rows]
            refusals = sum(1 for r in rows if r.get("refused"))
            correctness_ok = all(bool(r.get("correctness_ok", False)) for r in rows)

            med_ms = statistics.median(ms)
            mean_ms = statistics.mean(ms)
            sd_ms = statistics.stdev(ms) if len(ms) >= 2 else 0.0
            q25 = percentile(ms, 25.0)
            q75 = percentile(ms, 75.0)
            med_ops = statistics.median(ops_cnt)
            throughput_ops_s = round((med_ops / (med_ms / 1000.0)), 2) if med_ms > 0 else 0.0

            entry = {
                "n": len(rows),
                "p50_ms": round(med_ms, 3),
                "p95_ms": round(percentile(ms, 95.0), 3),
                "mean_ms": round(mean_ms, 3),
                "stdev_ms": round(sd_ms, 3),
                "iqr_ms": round(q75 - q25, 3),
                "min_ms": round(min(ms), 3),
                "max_ms": round(max(ms), 3),
                "throughput_ops_per_s": throughput_ops_s,
                "median_cpu_ms": round(statistics.median(cpu_ms), 3),
                "median_ctx_switches": round(statistics.median(csw), 1),
                "median_device_bytes": round(statistics.median(dev_bytes), 1),
                "median_trace_bytes": round(statistics.median(trace_bytes), 1),
                "refusals": refusals,
                "correctness_ok": correctness_ok,
            }
            if mount_ms:
                entry["p50_mount_ms"] = round(statistics.median(mount_ms), 3)
            if seal_ms:
                entry["p50_seal_ms"] = round(statistics.median(seal_ms), 3)
            if merge_ms:
                entry["p50_merge_ms"] = round(statistics.median(merge_ms), 3)
            # Preserve cache hit telemetry if present
            if any("cache_page_hits" in r for r in rows):
                entry["median_cache_page_hits"] = round(statistics.median([int(r.get("cache_page_hits", 0)) for r in rows]), 1)
                entry["median_cache_page_misses"] = round(statistics.median([int(r.get("cache_page_misses", 0)) for r in rows]), 1)
                entry["median_dcache_hits"] = round(statistics.median([int(r.get("dcache_hits", 0)) for r in rows]), 1)
                entry["median_dcache_neg_hits"] = round(statistics.median([int(r.get("dcache_neg_hits", 0)) for r in rows]), 1)
            summary[cond][wk] = entry
    return summary


def evaluate_conclusion(summary: dict) -> dict:
    """Apply pre-registered M11.4 decision rule strictly and honestly — even if native is slower."""
    fuse_p = summary.get("fuse_v1_uncached", {}).get(PRIMARY_WORKLOAD)
    nat_c = summary.get("native_cached", {}).get(PRIMARY_WORKLOAD)
    nat_u = summary.get("native_uncached", {}).get(PRIMARY_WORKLOAD)
    if not fuse_p or not nat_c:
        return {"status": "incomplete", "recommendation": "keep_fuse", "reason": "missing primary workload data"}

    gain_vs_fuse_pct = round(((fuse_p["p50_ms"] - nat_c["p50_ms"]) / fuse_p["p50_ms"]) * 100.0, 2) if fuse_p["p50_ms"] > 0 else 0.0
    gain_cache_vs_uncached_pct = (
        round(((nat_u["p50_ms"] - nat_c["p50_ms"]) / nat_u["p50_ms"]) * 100.0, 2)
        if nat_u and nat_u["p50_ms"] > 0
        else None
    )
    # Check noise: if IQR of either exceeds 50% of the absolute difference, flag noisy/inconclusive
    diff_ms = abs(fuse_p["p50_ms"] - nat_c["p50_ms"])
    noisy = (fuse_p["iqr_ms"] + nat_c["iqr_ms"]) > diff_ms and abs(gain_vs_fuse_pct) < 35.0

    warm_hits_proven = (
        summary.get("native_cached", {}).get("warm_read_4k", {}).get("median_cache_page_hits", 0) > 0
    )
    all_correct = all(
        w.get("correctness_ok", False)
        for cond in ("fuse_v1_uncached", "native_uncached", "native_cached")
        for w in summary.get(cond, {}).values()
    )

    if not all_correct:
        verdict = "correctness_regression"
        rec = "keep_fuse"
    elif noisy:
        verdict = "inconclusive_noisy"
        rec = "keep_fuse"
    elif gain_vs_fuse_pct >= MIN_USEFUL_GAIN_PCT and warm_hits_proven:
        verdict = "native_meets_threshold"
        rec = "native_viable_if_operating_cost_justified"
    elif gain_vs_fuse_pct > 0:
        verdict = "native_faster_below_threshold"
        rec = "keep_fuse"
    else:
        verdict = "native_slower_or_equal"
        rec = "keep_fuse"

    return {
        "primary_workload": PRIMARY_WORKLOAD,
        "min_useful_gain_pct": MIN_USEFUL_GAIN_PCT,
        "fuse_v1_uncached_p50_ms": fuse_p["p50_ms"],
        "native_uncached_p50_ms": nat_u["p50_ms"] if nat_u else None,
        "native_cached_p50_ms": nat_c["p50_ms"],
        "native_cached_vs_fuse_gain_pct": gain_vs_fuse_pct,
        "native_cached_vs_uncached_gain_pct": gain_cache_vs_uncached_pct,
        "warm_hits_proven": warm_hits_proven,
        "all_correctness_checks_passed": all_correct,
        "noisy": noisy,
        "verdict": verdict,
        "recommendation": rec,
    }


def publish_mixed(workspace, destination):
    """Use the same durable output and validation on both measured v1 paths."""
    from mounted import branch as fuse_branch
    from stable import layout

    start = time.perf_counter()
    report = fuse_branch.merge_to_quarantine(workspace, destination)
    require(report.get("status") == "quarantined" and report.get("verified") is True,
            f"mixed merge failed: {report}")
    files = layout.validate_image(destination.read_bytes(), include_data=True).files
    require(b"x * f + 1" in files["srv/app/calc.lua"].data
            and b"factor=4" in files["etc/tributary/factor.conf"].data
            and files["srv/app/l_extra.dat"].data == b"L" * 1024
            and files["etc/tributary/r_extra.dat"].data == b"R" * 1024,
            "mixed merge missing branch edits")
    return (time.perf_counter() - start) * 1000.0


def verify_sample_grid(samples, repeats):
    require(repeats >= MIN_REPEATS, "too few paired repetitions")
    expected = {(i, c, w) for i in range(repeats) for c in CONDITIONS for w in WORKLOADS}
    for row in samples:
        key = (row["repeat"], row["condition"], row["workload"])
        require(key in expected, f"duplicate or unexpected sample {key}")
        expected.remove(key)
        counts = dict(zip(WORKLOADS, (1, 1, 200, 400, 20, 10, 20, 10, 1)))
        require(row["ops_count"] == counts[row["workload"]], f"wrong operation count {key}")
        require(row["correctness_ok"] is True and row.get("ok", True) is True and not row.get("refused"),
                f"failed sample {key}")
        require(math.isfinite(row["elapsed_ms"]) and row["elapsed_ms"] > 0, f"bad timing {key}")
        if row["workload"] == PRIMARY_WORKLOAD and row["condition"] != "ext4_reference":
            require(0 < row["merge_ms"] < row["elapsed_ms"], f"invalid merge time {key}")
    require(not expected, f"missing {len(expected)} benchmark samples")


def analyze_bench_dir(out_dir: Path, repeats: int = MIN_REPEATS, *, save=False) -> dict:
    out_dir = Path(out_dir)
    samples_p = out_dir / "raw_samples.jsonl"
    if not samples_p.is_file():
        raise FileNotFoundError(f"missing {samples_p}; run guest benchmark suite in Linux 6.18.66 KVM VM first")
    samples = [json.loads(line) for line in samples_p.read_text(encoding="utf-8").splitlines() if line.strip()]
    verify_sample_grid(samples, repeats)
    summary = summarize_samples(samples)
    conclusion = evaluate_conclusion(summary)
    env_p = out_dir / "bench_env.json"
    env_meta = json.loads(env_p.read_text(encoding="utf-8")) if env_p.is_file() else {}
    v2_p = out_dir / "v2_separate.json"
    v2_meta = json.loads(v2_p.read_text(encoding="utf-8")) if v2_p.is_file() else None

    mixed = [r for r in samples if r["workload"] == PRIMARY_WORKLOAD and r["condition"] != "ext4_reference"]
    require(env_meta.get("repeats") == repeats and env_meta.get("kernel_warnings") == [],
            "environment or kernel warnings disagree with benchmark contract")
    eligible = (env_meta.get("mixed_pipeline") == "v1-durable-both-v1" and
                all(r.get("mixed_pipeline") == "v1-durable-both-v1" for r in mixed))
    conclusion["comparable_end_to_end"] = eligible
    conclusion["pre_merge_p50_ms"] = {
        c: round(statistics.median(r["elapsed_ms"] - r["merge_ms"] for r in mixed
                                   if r["condition"] == c), 3)
        for c in CONDITIONS[:3]
    }
    if not eligible:
        conclusion.update(verdict="inconclusive_unmatched_publication", recommendation="keep_fuse",
                          limitation="Recorded FUSE published and reverified a disk. Native merged in memory. "
                                     "Raw differences are descriptive only.")
    min_n = min(
        (summary.get(c, {}).get(PRIMARY_WORKLOAD, {}).get("n", 0) for c in ("fuse_v1_uncached", "native_uncached", "native_cached")),
        default=0,
    )
    report = {
        "milestone": "M11.4",
        "analyzed_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "requested_repeats": repeats,
        "observed_min_repeats": min_n,
        "environment": env_meta,
        "summary": summary,
        "v2_separate_table": v2_meta,
        "conclusion": conclusion,
        "gate_passed": bool(min_n >= repeats and conclusion["all_correctness_checks_passed"] and conclusion["warm_hits_proven"]),
    }
    report["performance_threshold_met"] = eligible and conclusion["verdict"] == "native_meets_threshold"
    if save:
        atomic_save(out_dir / "bench_summary.json", (json.dumps(report, indent=2) + "\n").encode())
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="M11.4 Benchmark analyzer & summary generator")
    ap.add_argument("--repeats", type=int, default=MIN_REPEATS)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--save", action="store_true", help="replace the generated analysis")
    args = ap.parse_args(argv)
    rep = analyze_bench_dir(args.out, repeats=args.repeats, save=args.save)
    print(json.dumps(rep["conclusion"], indent=2))
    return 0 if rep["gate_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""M12.1 Matched Benchmark Statistics, Paired Differences, and Pre-Registered Decision Rule.

Derived from reviewed `kernel/m11/tools/bench.py` (see `kernel/m12/diffs/bench.diff`).
Compatible with BOTH `kernel.m11.tools.bench` and `kernel.m12.tools.bench` on `runs/m12-bench-001`.

Usage:
  python3 -B -m kernel.m12.tools.bench --repeats 20 --out runs/m12-bench-001 [--save]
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

from device import require
from kernel.m11.tools.collector import atomic_save

# Pre-registered M11.4 / M12.1 benchmark contract (frozen BEFORE seeing measured numbers)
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

STAGE_FIELDS = (
    "setup_ms",
    "mount_ms",
    "workload_ms",
    "seal_ms",
    "conversion_ms",
    "publication_ms",
    "verification_ms",
    "merge_ms",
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


def publish_mixed_staged(workspace: Path, destination: Path) -> dict[str, float]:
    """Use identical durable 64 MiB publication, reopen, and validation on both v1 paths,
    returning separate `publication_ms`, `verification_ms`, and total `merge_ms`.
    """
    from mounted import branch as fuse_branch
    from stable import layout

    t0 = time.perf_counter()
    report = fuse_branch.merge_to_quarantine(workspace, destination)
    require(
        report.get("status") == "quarantined" and report.get("verified") is True,
        f"mixed merge failed: {report}",
    )
    t1 = time.perf_counter()

    # Independent reopen + full structural/content readback verification of the durable 64 MiB file
    files = layout.validate_image(destination.read_bytes(), include_data=True).files
    require(
        b"x * f + 1" in files["srv/app/calc.lua"].data
        and b"factor=4" in files["etc/tributary/factor.conf"].data
        and files["srv/app/l_extra.dat"].data == b"L" * 1024
        and files["etc/tributary/r_extra.dat"].data == b"R" * 1024,
        "mixed merge missing branch edits",
    )
    t2 = time.perf_counter()

    pub_ms = round((t1 - t0) * 1000.0, 3)
    ver_ms = round((t2 - t1) * 1000.0, 3)
    tot_ms = round((t2 - t0) * 1000.0, 3)
    return {
        "publication_ms": pub_ms,
        "verification_ms": ver_ms,
        "merge_ms": tot_ms,
    }


def publish_mixed(workspace: Path, destination: Path) -> float:
    return publish_mixed_staged(workspace, destination)["merge_ms"]


def _paired_summary(samples: list[dict], workload: str, baseline_cond: str, candidate_cond: str) -> dict | None:
    base_by_rep = {
        r["repeat"]: float(r["elapsed_ms"])
        for r in samples
        if r["workload"] == workload and r["condition"] == baseline_cond
    }
    cand_by_rep = {
        r["repeat"]: float(r["elapsed_ms"])
        for r in samples
        if r["workload"] == workload and r["condition"] == candidate_cond
    }
    common = sorted(set(base_by_rep) & set(cand_by_rep))
    if not common:
        return None
    diffs = [base_by_rep[i] - cand_by_rep[i] for i in common]
    pcts = [((base_by_rep[i] - cand_by_rep[i]) / base_by_rep[i]) * 100.0 for i in common if base_by_rep[i] > 0]
    med_base = statistics.median(base_by_rep[i] for i in common)
    med_cand = statistics.median(cand_by_rep[i] for i in common)
    q25 = percentile(diffs, 25.0)
    q75 = percentile(diffs, 75.0)
    return {
        "pairs": len(common),
        "baseline": baseline_cond,
        "candidate": candidate_cond,
        "baseline_median_ms": round(med_base, 3),
        "candidate_median_ms": round(med_cand, 3),
        "ratio_reduction_pct": round(100.0 * (1.0 - (med_cand / med_base)), 2) if med_base > 0 else 0.0,
        "paired_diff_p50_ms": round(statistics.median(diffs), 3),
        "paired_diff_p95_ms": round(percentile(diffs, 95.0), 3),
        "paired_diff_mean_ms": round(statistics.mean(diffs), 3),
        "paired_diff_stdev_ms": round(statistics.stdev(diffs), 3) if len(diffs) >= 2 else 0.0,
        "paired_diff_iqr_ms": round(q75 - q25, 3),
        "paired_diff_min_ms": round(min(diffs), 3),
        "paired_diff_max_ms": round(max(diffs), 3),
        "paired_pct_p50": round(statistics.median(pcts), 2) if pcts else 0.0,
        "candidate_faster_pairs": sum(1 for d in diffs if d > 0),
    }


def summarize_samples(samples: list[dict]) -> dict:
    """Aggregate raw per-repetition benchmark samples into p50, p95, mean, stdev, IQR, stages, and counters."""
    by_cond_wk: dict[str, dict[str, list[dict]]] = {}
    for row in samples:
        by_cond_wk.setdefault(row["condition"], {}).setdefault(row["workload"], []).append(row)

    summary: dict[str, dict[str, dict]] = {}
    for cond, wmap in sorted(by_cond_wk.items()):
        summary[cond] = {}
        for wk, rows in sorted(wmap.items()):
            ms = [float(r["elapsed_ms"]) for r in rows]
            cpu_ms = [float(r.get("cpu_user_ms", 0.0)) + float(r.get("cpu_sys_ms", 0.0)) for r in rows]
            csw = [int(r.get("voluntary_csw", 0)) + int(r.get("involuntary_csw", 0)) for r in rows]
            dev_vals = [
                int(r["device_read_bytes"]) + int(r["device_write_bytes"])
                for r in rows
                if r.get("device_bytes_available", True)
                and r.get("device_read_bytes") is not None
                and r.get("device_write_bytes") is not None
            ]
            trace_vals = [int(r["trace_bytes"]) for r in rows if r.get("trace_bytes") is not None]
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

            entry: dict = {
                "n": len(rows),
                "p50_ms": round(med_ms, 3),
                "p95_ms": round(percentile(ms, 95.0), 3),
                "mean_ms": round(mean_ms, 3),
                "stdev_ms": round(sd_ms, 3),
                "iqr_ms": round(q75 - q25, 3),
                "min_ms": round(min(ms), 3),
                "max_ms": round(max(ms), 3),
                "throughput_ops_per_s": throughput_ops_s,
                "median_harness_cpu_ms": round(statistics.median(cpu_ms), 3),
                "median_cpu_ms": round(statistics.median(cpu_ms), 3),
                "median_ctx_switches": round(statistics.median(csw), 1),
                "median_device_bytes": round(statistics.median(dev_vals), 1) if dev_vals else None,
                "median_trace_bytes": round(statistics.median(trace_vals), 1) if trace_vals else None,
                "refusals": refusals,
                "correctness_ok": correctness_ok,
            }
            for sf in STAGE_FIELDS:
                vals = [float(r[sf]) for r in rows if r.get(sf) is not None]
                if vals:
                    entry[f"p50_{sf}"] = round(statistics.median(vals), 3)
            if any("cache_page_hits" in r for r in rows):
                entry["median_cache_page_hits"] = round(statistics.median([int(r.get("cache_page_hits", 0)) for r in rows]), 1)
                entry["median_cache_page_misses"] = round(statistics.median([int(r.get("cache_page_misses", 0)) for r in rows]), 1)
                entry["median_dcache_hits"] = round(statistics.median([int(r.get("dcache_hits", 0)) for r in rows]), 1)
                entry["median_dcache_neg_hits"] = round(statistics.median([int(r.get("dcache_neg_hits", 0)) for r in rows]), 1)
            summary[cond][wk] = entry
    return summary


def evaluate_conclusion(summary: dict, samples: list[dict]) -> dict:
    """Apply pre-registered M12.1 / M11.4 decision rule strictly and honestly."""
    fuse_p = summary.get("fuse_v1_uncached", {}).get(PRIMARY_WORKLOAD)
    nat_c = summary.get("native_cached", {}).get(PRIMARY_WORKLOAD)
    nat_u = summary.get("native_uncached", {}).get(PRIMARY_WORKLOAD)
    if not fuse_p or not nat_c:
        return {"status": "incomplete", "recommendation": "keep_fuse", "reason": "missing primary workload data"}

    gain_vs_fuse_pct = round(100.0 * (1.0 - (nat_c["p50_ms"] / fuse_p["p50_ms"])), 2) if fuse_p["p50_ms"] > 0 else 0.0
    gain_cache_vs_uncached_pct = (
        round(100.0 * (1.0 - (nat_c["p50_ms"] / nat_u["p50_ms"])), 2)
        if nat_u and nat_u["p50_ms"] > 0
        else None
    )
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
        "paired_native_cached_vs_fuse_v1_uncached": _paired_summary(samples, PRIMARY_WORKLOAD, "fuse_v1_uncached", "native_cached"),
        "paired_native_cached_vs_native_uncached": _paired_summary(samples, PRIMARY_WORKLOAD, "native_uncached", "native_cached"),
        "paired_native_uncached_vs_fuse_v1_uncached": _paired_summary(samples, PRIMARY_WORKLOAD, "fuse_v1_uncached", "native_uncached"),
        "warm_hits_proven": warm_hits_proven,
        "all_correctness_checks_passed": all_correct,
        "noisy": noisy,
        "verdict": verdict,
        "recommendation": rec,
    }


def verify_sample_grid(samples: list[dict], repeats: int) -> None:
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


def analyze_bench_dir(out_dir: Path, repeats: int = 20, *, save: bool = False) -> dict:
    out_dir = Path(out_dir)
    samples_p = out_dir / "raw_samples.jsonl"
    if not samples_p.is_file():
        raise FileNotFoundError(f"missing {samples_p}")
    samples = [json.loads(line) for line in samples_p.read_text(encoding="utf-8").splitlines() if line.strip()]
    verify_sample_grid(samples, repeats)
    summary = summarize_samples(samples)
    conclusion = evaluate_conclusion(summary, samples)
    env_p = out_dir / "bench_env.json"
    env_meta = json.loads(env_p.read_text(encoding="utf-8")) if env_p.is_file() else {}
    v2_p = out_dir / "v2_separate.json"
    v2_meta = json.loads(v2_p.read_text(encoding="utf-8")) if v2_p.is_file() else None

    mixed = [r for r in samples if r["workload"] == PRIMARY_WORKLOAD and r["condition"] != "ext4_reference"]
    require(env_meta.get("repeats") == repeats and env_meta.get("kernel_warnings") == [],
            "environment or kernel warnings disagree with benchmark contract")
    eligible = (
        env_meta.get("mixed_pipeline") == "v1-durable-both-v1"
        and all(r.get("mixed_pipeline") == "v1-durable-both-v1" for r in mixed)
    )
    conclusion["comparable_end_to_end"] = eligible
    conclusion["pre_merge_p50_ms"] = {
        c: round(statistics.median(r["elapsed_ms"] - r["merge_ms"] for r in mixed if r["condition"] == c), 3)
        for c in CONDITIONS[:3]
    }
    conclusion["stage_medians_ms"] = {
        c: {
            sf: summary[c][PRIMARY_WORKLOAD].get(f"p50_{sf}")
            for sf in STAGE_FIELDS
            if f"p50_{sf}" in summary[c][PRIMARY_WORKLOAD]
        }
        for c in ("fuse_v1_uncached", "native_uncached", "native_cached", "fuse_v1_cached_diagnostic")
        if c in summary and PRIMARY_WORKLOAD in summary[c]
    }
    if not eligible:
        conclusion.update(
            verdict="inconclusive_unmatched_publication",
            recommendation="keep_fuse",
            limitation="Not all measured mixed_workflow rows used v1-durable-both-v1.",
        )

    min_n = min(
        (summary.get(c, {}).get(PRIMARY_WORKLOAD, {}).get("n", 0) for c in ("fuse_v1_uncached", "native_uncached", "native_cached")),
        default=0,
    )
    report = {
        "milestone": "M12.1",
        "analyzed_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "requested_repeats": repeats,
        "observed_min_repeats": min_n,
        "total_samples": len(samples),
        "environment": env_meta,
        "summary": summary,
        "v2_separate_table": v2_meta,
        "conclusion": conclusion,
        "gate_passed": bool(
            min_n >= repeats
            and eligible
            and conclusion["all_correctness_checks_passed"]
            and conclusion["warm_hits_proven"]
        ),
        "performance_threshold_met": bool(eligible and conclusion["verdict"] == "native_meets_threshold"),
    }
    if save:
        atomic_save(out_dir / "bench_summary.json", (json.dumps(report, indent=2) + "\n").encode())
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="M12.1 Matched Benchmark Analyzer")
    ap.add_argument("--repeats", type=int, default=20)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--save", action="store_true", help="write bench_summary.json")
    args = ap.parse_args(argv)
    rep = analyze_bench_dir(args.out, repeats=args.repeats, save=args.save)
    print(json.dumps(rep["conclusion"], indent=2))
    return 0 if rep["gate_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

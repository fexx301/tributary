#!/usr/bin/env python3
"""Recompute the M11 and M12 disk results offline. No mounts, guest code or cloud calls."""
import argparse
import json
import lzma
import sys
import tarfile
import tempfile
from pathlib import Path

if sys.version_info < (3, 12):
    sys.exit("Use Python 3.12 or newer for the native disk replay.")

from device import Refusal, require
from kernel.m11.tests.matrix import verify_matrix_run
from kernel.m11.tests.reference import check_hands
from kernel.m11.tools.bench import analyze_bench_dir as old_analyzer
from kernel.m11.tools.doctor import verify_probe_evidence
from kernel.m11.verify import verify_live_run
from kernel.m12.tools.bench import analyze_bench_dir
from kernel.m12.tools.review import check_bench, check_probe
from kernel.m12.verify import verify_live_native_root
from merge import digest, load
from recording import ROOT, checked, extract
from stable import layout
from stable.recorder import StableVolume


def check_sources(tag, summary):
    # Captured machine drivers are documentation only. Never import the lab controller.
    sources = summary["source_digests"]
    module = "tributary_stable.ko" if tag == "m11" else "tributary_stable_m12.ko"
    expected = {"device.py", "merge.py", "stable/layout.py", "stable/combiner.py",
                "kernel/m11/tools/codec.py", "kernel/m11/tools/controller.py",
                "guest.py", "stage_merge.py", "live.mjs", module}
    if tag == "m11":
        expected_driver = "e129de9568f08e9e8d6e60d49297b504ac2f9d78377b52315ff17780bf29fe3f"
        require(digest((ROOT / "kernel/m11/fs/tributary_stable.c").read_bytes()) == expected_driver,
                "M11 driver differs from the reviewed source")
    if tag == "m12":
        expected.update({"eval", "kernel/m12/fs/tributary_stable.c", "kernel/m12/eval/eval.c"})
        require(sources["eval"] == summary["eval_sha256"], "evaluator digest mismatch")
    require(set(sources) == expected and sources[module] == summary["driver_ko_sha256"],
            "native artifact inventory mismatch")
    header = ROOT / "kernel" / tag / "fs/tributary_stable_uapi.h"
    require(digest(header.read_bytes()) == "40352ef7ed110d51b6fb3251102b7e87e198185a4539377598a6a7dac89daab2",
            "driver interface differs from the reviewed source")
    for name in sorted(expected - {"eval", module}):
        if name in {"guest.py", "stage_merge.py", "live.mjs"}:
            doc = (ROOT / "capture" / tag / (name + ".md")).read_bytes()
            _, block, _ = doc.split(b"````")
            body = block.split(b"\n", 1)[1]
        else:
            body = (ROOT / name).read_bytes()
        require(digest(body) == sources[name], f"{tag}: captured source differs from {name}")


def check_skew(matrix):
    """Reconstruct the invalid diff-only result in RAM and compare to the recorded control."""
    cases = load(matrix / "hand_cases.json")["cases"]
    check_hands(cases)
    duty = cases["cached_write_skew_negative_control"]
    io = duty["unsafe_prewarmed_comparisons"]["block_io_below_fs"]
    image = bytearray(lzma.decompress((matrix / "base.img.xz").read_bytes()))
    require(digest(image) == load(matrix / "guest_matrix_summary.json")["base_sha256"],
            "skew control ancestor changed")
    vol = StableVolume(image)
    names = ("app/duty_a.txt", "app/duty_b.txt")
    initial = [int(vol.read_file(name)) for name in names]
    require(initial == [1, 1], "unexpected initial duty state")
    serial = []
    for order in ((0, 1), (1, 0)):
        state = initial.copy()
        for i in order:
            if state[1-i]:
                state[i] = 0
        serial.append(state)
    for name in names:
        meta = vol.stat_file(name)
        for value in (b"", b"0\n"):  # open with truncation, then write
            vol.write_file(name, value, mode=meta["mode"], uid=meta["uid"], gid=meta["gid"])
    impossible = [int(vol.read_file(name)) for name in names]
    require(impossible not in serial and digest(image) == io["naive_output_sha256"],
            "unexpected write-skew outcome")
    require(duty["native_vfs_caught_b_read_in_left"] and duty["native_vfs_caught_a_read_in_right"],
            "missing logical read")
    return {"prewarmed_device_reads": [io["left_io_read_ranges"], io["right_io_read_ranges"]],
            "cache_hits": [duty["left_cache_page_hits"], duty["right_cache_page_hits"]],
            "serial_orders": serial, "diff_only": impossible,
            "supported_refusal": duty["supported_comparisons"]["candidate"]["reason"]}


def verify_one(tag, runs, full):
    live = runs / f"{tag}-live-001"
    probe = runs / f"{tag}-probe-001"
    matrix = runs / f"{tag}-matrix-001"
    summary = load(live / "summary.json")
    check_sources(tag, summary)
    module = summary["driver_ko_sha256"]
    require(load(matrix / "guest_matrix_summary.json")["module_sha256"] == module,
            "matrix and live module differ")
    result = {"driver_sha256": module}
    if tag == "m11":
        require(verify_probe_evidence(probe)["m11_0_gate_passed"], "stock guest probe failed")
        result["live"] = verify_live_run(live, require_live=True, require_native=True)
        result["skew"] = check_skew(matrix)
    else:
        info = load(probe / "probe_summary.json")
        check_probe(probe, info)
        require(module == info["tributary_stable_m12_ko_sha256"] and
                info["eval_sha256"] == summary["eval_sha256"], "probe and live artifacts differ")
        result["live"] = verify_live_native_root(live, require_live=True, require_native_root=True)
        console = (live / "evidence/boot_logs/arithmetic_merged.log").read_text()
        snippet = checked("native-root.log").decode()
        require(console.rstrip().endswith(snippet.rstrip()), "published native root log differs")
        bench = runs / "m12-bench-001"
        report = analyze_bench_dir(bench, repeats=20)
        check_bench(runs, report)
        earlier = old_analyzer(bench, repeats=20)
        require(report["gate_passed"] and earlier["performance_threshold_met"] and
                earlier["conclusion"]["native_cached_vs_fuse_gain_pct"] ==
                report["conclusion"]["native_cached_vs_fuse_gain_pct"], "benchmark analyzers disagree")
        result["benchmark"] = report["conclusion"]
        result["benchmark_driver"] = report["environment"]["driver_ko_sha256"]
    if full:
        checked_matrix = verify_matrix_run(matrix, seed=20261228, total_pairs=1000)
        require(checked_matrix["gate_passed"], f"{tag}: regression matrix failed")
        result["matrix"] = checked_matrix
    return result


def replay(full=False):
    results = {}
    with tempfile.TemporaryDirectory(prefix="tributary-native-") as tmp:
        for tag in ("m11", "m12"):
            runs = extract(f"{tag}.tar.xz", Path(tmp) / tag)
            results[tag] = verify_one(tag, runs, full)
    require(results["m11"]["driver_sha256"] == results["m12"]["benchmark_driver"],
            "benchmark did not use the M11 module")
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full", action="store_true", help="also check both 1,000-pair matrices")
    parser.add_argument("--json", action="store_true", help="print the full verification report")
    args = parser.parse_args()
    try:
        results = replay(args.full)
    except (Refusal, OSError, ValueError, KeyError, RuntimeError, tarfile.TarError) as exc:
        sys.exit(f"Native replay failed: {exc}")
    if args.json:
        print(json.dumps(results, indent=2))
        return
    skew = results["m11"]["skew"]
    print("Tributary Disk  /  offline verification")
    print("\nPrewarmed lab control")
    print(f"  Serial orders {skew['serial_orders']}   Diff only {skew['diff_only']}")
    print(f"  Device read ranges {skew['prewarmed_device_reads']}   Logical cache hits {skew['cache_hits']}")
    print("  Supported run refused:", skew["supported_refusal"])
    for tag, title in [("m11", "Stock OCI guest / native secondary disk"),
                       ("m12", "Custom EFI kernel / native root on vdb / EFI on vda")]:
        live = results[tag]["live"]
        print(f"\n{tag.upper()}  {title}")
        print(f"  Writer down {live['worker_down_utc']}   {live['unique_consumer_boot_ids']} distinct boots")
        for case, result in live["consumers"].items():
            answer = result["app_result"] if result["app_ok"] else "failed"
            print(f"  {case:<22} {answer:>6}   {result['promotion_verdict']}")
        print("  Refused before publication:", ", ".join(live["refused_cases"]))
        if args.full:
            m = results[tag]["matrix"]
            print(f"  Matrix: {m['accepted']} accepted, {m['refused']} refused,"
                  f" {m['replayed_deduplicated_deltas']} saved pairs replayed")
    bench = results["m12"]["benchmark"]
    print("\nMatched v1 workflow (median, 20 paired runs)")
    print(f"  Python FUSE  {bench['fuse_v1_uncached_p50_ms']:.2f} ms")
    print(f"  Native       {bench['native_cached_p50_ms']:.2f} ms"
          f"   {bench['native_cached_vs_fuse_gain_pct']:.2f}% less time")


if __name__ == "__main__":
    main()

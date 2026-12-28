#!/usr/bin/env python3
"""Recompute the recorded disk merges and check the six guest boots offline."""
import argparse
import json
from pathlib import Path
import sys
import tarfile
import tempfile

if sys.version_info < (3, 12):
    sys.exit("Use Python 3.12 or newer for the disk replay.")

from device import Refusal, require
from machine.m10.verify import verify_run
from recording import check_capture, extract


def replay():
    with tempfile.TemporaryDirectory(prefix="tributary-disk-") as tmp:
        live = extract("live.tar.xz", Path(tmp) / "live")
        summary = check_capture(live)
        report = verify_run(live, require_live_virtax=True)
        control = verify_run(extract("local.tar.xz", Path(tmp) / "local"))
        require(not control["is_live_vm_boot"], "Local control misclassified as a VM boot")
        events = [json.loads(line) for line in (live / "evidence/events.jsonl").read_text().splitlines()]
        report["writer_down_utc"] = next(e["t"] for e in events if e.get("dead") is True)
        report["first_consumer_utc"] = min(c["consumer"]["provider"]["started_utc"]
                                            for c in summary["cases"].values() if "consumer" in c)
        report["active_case"] = summary["active_promoted_case"]
        report["source_files_checked"] = len(summary["source_digests"])
        report["local_control_verified"] = control["verified"]
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", action="store_true", help="include disk digests and boot IDs")
    args = parser.parse_args()
    try:
        result = replay()
    except (Refusal, OSError, ValueError, KeyError, RuntimeError, tarfile.TarError) as exc:
        sys.exit(f"Disk replay failed: {exc}")
    if args.json:
        print(json.dumps(result, indent=2))
        return

    print(f"Tributary Disk   {result['run_id']}   offline replay")
    print(f"Writer down      {result['writer_down_utc']}")
    print(f"First consumer   {result['first_consumer_utc']}\n")
    print(f"{'Case':<23} {'Result':>6}   Decision")
    for name, case in result["cases"].items():
        if "boot_id" not in case:
            value, decision = "-", "refused before boot (" + case["reason"] + ")"
        else:
            value = case["result"] if case["app_ok"] else "failed"
            decision = case["promotion_verdict"]
        print(f"{name:<23} {value:>6}   {decision}")
    print(f"\nVerified {result['unique_boot_ids']} distinct boots. Active image: {result['active_case']}")


if __name__ == "__main__":
    main()

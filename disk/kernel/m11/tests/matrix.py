"""M11.3 Matrix verification CLI (`python3 -B -m kernel.m11.tests.matrix --seed 20261228 --pairs 1000 --out runs/m11-matrix-001`).

Supports:
  - Offline verification & replay of a collected Linux 6.18.66 guest matrix run (`--out runs/m11-matrix-001`)
  - Checking seed/count alignment, zero wrong acceptances, zero missed conflicts, zero unexplained refusals,
    every declared independent case succeeding, and full reconstruction of sampled deduplicated deltas.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import lzma
from pathlib import Path
import sys
import time

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal, require
from kernel.m11.tests.reference import check_guest_gates, check_hands, expected_digest, expected_conflict
from merge import digest
from stable import combiner, layout
from kernel.m11.tests.workload_matrix import (
    CATEGORY_COUNTS,
    DEFAULT_PAIRS,
    DEFAULT_SEED,
    MATRIX_DIRS,
    build_matrix_base_image,
    catalog_to_comparable_tree,
    generate_seeded_pairs,
    run_ordinary_dir_serial_oracle,
)
from kernel.m11.tools.codec import decode_block_delta, receipt_to_tracked_trace
from kernel.m11.tools.collector import atomic_save


def verify_matrix_run(out_dir: Path, seed: int = DEFAULT_SEED, total_pairs: int = DEFAULT_PAIRS, *, save=False) -> dict:
    out_dir = Path(out_dir)
    pairs_jsonl = out_dir / "pairs_1000.jsonl"
    hand_json = out_dir / "hand_cases.json"
    summary_json = out_dir / "guest_matrix_summary.json"
    require(pairs_jsonl.is_file(), f"missing {pairs_jsonl}")
    require(hand_json.is_file(), f"missing {hand_json}")
    require(summary_json.is_file(), f"missing {summary_json}")

    expected_pairs = generate_seeded_pairs(seed, total_pairs)
    rows = [json.loads(line) for line in pairs_jsonl.read_text(encoding="utf-8").splitlines() if line.strip()]
    require(len(rows) == total_pairs, f"expected {total_pairs} pair rows, got {len(rows)}")

    by_id = {r["pair_id"]: r for r in rows}
    require(len(by_id) == total_pairs, "duplicate pair_id in pairs_1000.jsonl")

    wrong_accepts = 0
    missed_conflicts = 0
    unexplained_refusals = 0
    kernel_executed = 0
    offline_model = 0
    accepted = 0
    refused = 0
    cat_breakdown: dict[str, dict[str, int]] = {}

    base_img, _ = build_matrix_base_image()
    require(lzma.decompress((out_dir / "base.img.xz").read_bytes()) == base_img, "wrong base image")
    catalog = layout.validate_image(base_img, include_data=True)
    require([r["pair_id"] for r in rows] == [e["pair_id"] for e in expected_pairs], "run order mismatch")
    sample_plan = {}
    sampled = Counter()
    for exp in expected_pairs:
        r = by_id.get(exp["pair_id"])
        require(r is not None, f"missing pair_id {exp['pair_id']}")
        require(r["category"] == exp["category"], f"pair {exp['pair_id']}: category mismatch")
        require(r["expected"] == exp["expected"], f"pair {exp['pair_id']}: expected mismatch")
        require(r["mode"] == exp["mode"], f"pair {exp['pair_id']}: mode mismatch")

        require(exp["run_order"] == r["run_order"], "wrong run ordinal")
        if sampled[exp["category"]] < 4:
            sample_plan[f"pair_{exp['pair_id']:04d}_{exp['category']}"] = exp
            sampled[exp["category"]] += 1
        conflict = expected_conflict(exp)
        require(bool(conflict) == (exp["expected"] == "refuse"), "seeded contract disagrees with footprint")
        if conflict:
            require(r["reason"] == conflict and r["merged_sha256"] is None,
                    f"pair {exp['pair_id']}: unexpected refusal reason or output")
        else:
            require(r["reason"] is None and r["oracle_lr_rl_match"] is True and
                    r["merged_sha256"] == expected_digest(base_img, catalog, exp),
                    f"pair {exp['pair_id']}: reference image digest mismatch")
        if r.get("executed_in_kernel") is True:
            kernel_executed += 1
        else:
            offline_model += 1

        c_entry = cat_breakdown.setdefault(exp["category"], {"total": 0, "accepted": 0, "refused": 0, "oracle_ok": 0})
        c_entry["total"] += 1
        verdict = r["verdict"]
        if verdict == "accepted":
            accepted += 1
            c_entry["accepted"] += 1
            if exp["expected"] != "accept":
                wrong_accepts += 1
                missed_conflicts += 1
            if not r.get("oracle_lr_rl_match"):
                wrong_accepts += 1
            else:
                c_entry["oracle_ok"] += 1
        elif verdict == "refused":
            refused += 1
            c_entry["refused"] += 1
            if exp["expected"] != "refuse":
                unexplained_refusals += 1
            if not r.get("reason"):
                unexplained_refusals += 1
            else:
                c_entry["oracle_ok"] += 1
        else:
            unexplained_refusals += 1

    # Independently reconstruct and replay ALL saved deduplicated deltas + receipts offline!
    base_sha = digest(base_img)
    samples_dir = out_dir / "deltas"
    replayed_deltas = 0
    require(samples_dir.is_dir(), "no archived samples")
    require({x.name for x in samples_dir.iterdir() if x.is_dir()} == set(sample_plan),
            "expected first four samples of every category")
    for case_dir in sorted(samples_dir.iterdir()):
        if not case_dir.is_dir():
            continue
        manifest = json.loads((case_dir / "manifest.json").read_text(encoding="utf-8"))
        rec_l = json.loads((case_dir / "left.receipt.json").read_text(encoding="utf-8"))
        rec_r = json.loads((case_dir / "right.receipt.json").read_text(encoding="utf-8"))
        left_bytes = decode_block_delta(base_img, (case_dir / "left.delta.xz").read_bytes())
        right_bytes = decode_block_delta(base_img, (case_dir / "right.delta.xz").read_bytes())
        meta = json.loads((case_dir / "case_meta.json").read_text(encoding="utf-8"))
        plan = sample_plan[case_dir.name]
        row = by_id[plan["pair_id"]]
        require(meta == {**plan, **{k: row[k] for k in ("verdict", "reason", "merged_sha256")}},
                f"{case_dir.name}: sample differs from seed or recorded row")
        for side, rec in (("left", rec_l), ("right", rec_r)):
            require(rec["recording_mode"] == "native_" + plan["mode"], "wrong sample mode")
            for field in ("reads", "writes"):
                require(sum(n for _,n in rec[field]) == row[f"{side}_{field}"], "sample footprint drift")
        require(manifest["base_sha256"] == base_sha, f"{case_dir.name}: base_sha256 mismatch")
        traces = {
            "left": receipt_to_tracked_trace(rec_l, manifest, "left", expected_image_sha=digest(left_bytes)),
            "right": receipt_to_tracked_trace(rec_r, manifest, "right", expected_image_sha=digest(right_bytes)),
        }
        rep: dict = {}
        if meta["expected"] == "accept":
            merged = combiner.combine_bytes(base_img, left_bytes, right_bytes, manifest, traces, rep)
            layout.validate_image(merged)
            require(digest(merged) == meta["merged_sha256"], f"{case_dir.name}: recomputed merged SHA mismatch")
            # Cross-check against independent ordinary-directory dual LR/RL oracle offline (ignoring uid/gid if non-root macOS)
            oracle = run_ordinary_dir_serial_oracle(
                base_img, MATRIX_DIRS, meta["left_ops"], meta["right_ops"], apply_chown=False
            )
            require(oracle["LR"]["tree"] == oracle["RL"]["tree"], f"{case_dir.name}: LR != RL")
            got_tree = catalog_to_comparable_tree(merged, check_owner=False)
            require(got_tree == oracle["LR"]["tree"], f"{case_dir.name}: merged catalog != ordinary-dir oracle")
        else:
            # Must refuse! Never swallow unexpected-success assertion as expected refusal!
            threw_refusal = False
            try:
                combiner.combine_bytes(base_img, left_bytes, right_bytes, manifest, traces, rep)
            except Refusal as exc:
                require(str(exc) == row["reason"] and rep.get("conflicts"),
                        f"{case_dir.name}: unrelated refusal: {exc}")
                threw_refusal = True
            require(threw_refusal, f"{case_dir.name}: expected Refusal but combine_bytes succeeded!")
        replayed_deltas += 1
    hand = json.loads(hand_json.read_text(encoding="utf-8"))
    check_hands(hand["cases"])
    check_guest_gates(json.loads((out_dir / "m11_1_interop.json").read_bytes()),
                      json.loads((out_dir / "m11_2_deps.json").read_bytes()))
    hand_failed = [k for k, v in hand.get("cases", {}).items() if not v.get("passed")]
    guest_summary = json.loads(summary_json.read_text(encoding="utf-8"))

    require(guest_summary["seed"] == seed and guest_summary["total_pairs"] == total_pairs
            and guest_summary["kernel_executed_pairs"] == kernel_executed
            and guest_summary["offline_model_pairs"] == offline_model
            and guest_summary["base_sha256"] == base_sha and not guest_summary["kernel_warnings"]
            and guest_summary["saved_stratified_deltas"] == len(sample_plan), "guest summary drift")
    gate_passed = (
        wrong_accepts == 0
        and missed_conflicts == 0
        and unexplained_refusals == 0
        and kernel_executed == total_pairs
        and offline_model == 0
        and len(hand_failed) == 0
        and replayed_deltas == len(sample_plan)
    )

    result = {
        "milestone": "M11.3",
        "verified_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "seed": seed,
        "total_pairs": total_pairs,
        "kernel_executed_pairs": kernel_executed,
        "offline_model_pairs": offline_model,
        "accepted": accepted,
        "refused": refused,
        "wrong_acceptances": wrong_accepts,
        "missed_conflicts": missed_conflicts,
        "unexplained_refusals": unexplained_refusals,
        "hand_cases_total": len(hand.get("cases", {})),
        "hand_cases_failed": hand_failed,
        "reference_image_digests_checked": accepted,
        "predicted_conflict_reasons_checked": refused,
        "replayed_deduplicated_deltas": replayed_deltas,
        "category_breakdown": cat_breakdown,
        "guest_kernel": guest_summary.get("guest_kernel"),
        "module_sha256": guest_summary.get("module_sha256"),
        "gate_passed": gate_passed,
    }
    if save:
        atomic_save(out_dir / "matrix_verified.json", (json.dumps(result, indent=2) + "\n").encode())
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="M11.3 Seeded matrix & hand-case verifier")
    ap.add_argument("--seed", type=int, default=DEFAULT_SEED)
    ap.add_argument("--pairs", type=int, default=DEFAULT_PAIRS)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--save", action="store_true", help="replace the generated report")
    args = ap.parse_args(argv)
    res = verify_matrix_run(args.out, seed=args.seed, total_pairs=args.pairs, save=args.save)
    print(json.dumps(res, indent=2))
    return 0 if res["gate_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

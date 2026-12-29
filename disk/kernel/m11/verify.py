"""Verify the captured M11 guest runs. Run python3 -B disk/native.py from the repo root."""
from __future__ import annotations

import hashlib
import json
import lzma
from pathlib import Path
import sys

# Support running both from repo root (kernel/m11/verify.py) and from extracted bundle root (verify.py)
_THIS = Path(__file__).resolve()
for _cand in (_THIS.parent, _THIS.parents[2] if len(_THIS.parents) >= 3 else _THIS.parent):
    if (_cand / "stable" / "combiner.py").is_file():
        ROOT_DIR = _cand
        break
else:
    ROOT_DIR = _THIS.parent

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal, require
from merge import digest, encode, load
from stable import combiner, layout
from kernel.m11.tools.codec import (
    decode_block_delta,
    receipt_to_tracked_trace,
    validate_receipt,
)

REQUIRED_LIVE_CASES = (
    "arithmetic_base",
    "arithmetic_left",
    "arithmetic_right",
    "arithmetic_merged",
    "unseen_merged",
    "conflict",
    "cached_write_skew",
    "missing_trace",
    "mismatch_merged",
)

POSITIVE_CONSUMER_CASES = (
    "arithmetic_base",
    "arithmetic_left",
    "arithmetic_right",
    "arithmetic_merged",
    "unseen_merged",
    "mismatch_merged",
)


def _check_native_mountinfo(mountinfo: str | None, label: str, *, require_ro: bool = False) -> None:
    require(type(mountinfo) is str and len(mountinfo) > 0, f"{label}: missing mountinfo")
    low = mountinfo.lower()
    for bad in ("fuse", "fuseblk", "pyfuse3", "fusectl"):
        require(bad not in low, f"{label}: false FUSE attribution detected in mountinfo ({mountinfo!r})")
    require(" - tributary_stable " in mountinfo, f"{label}: mountinfo is not native tributary_stable ({mountinfo!r})")
    if require_ro:
        # In Linux /proc/self/mountinfo, field 5 (0-indexed) is mount options (e.g. 'ro,relatime')
        parts = mountinfo.split(" ")
        require(len(parts) >= 6, f"{label}: malformed mountinfo")
        opts = parts[5].split(",")
        require("ro" in opts, f"{label}: expected read-only consumer mount, got options {parts[5]!r}")


def _iso_lt(t1: str, t2: str, label: str) -> None:
    require(type(t1) is str and type(t2) is str and len(t1) >= 20 and len(t2) >= 20, f"{label}: malformed timestamps {t1!r}, {t2!r}")
    require(t1 < t2, f"{label}: chronological violation ({t1} is not before {t2})")


def _recompute_expected_storage(
    base_bytes: bytes,
    left_bytes: bytes,
    right_bytes: bytes,
    manifest: dict,
    left_receipt: dict,
    right_receipt: dict,
    *,
    expect_accept: bool,
    expected_refusal_substr: str | None = None,
    expected_conflict_block: int | None = None,
    label: str = "",
) -> tuple[bytearray | None, dict]:
    """Recompute format-blind block merge via unmodified stable/combiner.py.

    CRITICAL: Never catches the verifier's own unexpected-success Refusal as an expected refusal!
    """
    rep: dict = {}
    refused = False
    refusal_reason = ""
    merged: bytearray | None = None

    try:
        traces = {
            "left": receipt_to_tracked_trace(left_receipt, manifest, "left", expected_image_sha=digest(left_bytes)),
            "right": receipt_to_tracked_trace(right_receipt, manifest, "right", expected_image_sha=digest(right_bytes)),
        }
        merged = combiner.combine_bytes(base_bytes, left_bytes, right_bytes, manifest, traces, rep)
    except Refusal as exc:
        refused = True
        refusal_reason = str(exc)

    if expect_accept:
        require(not refused, f"{label}: unexpected refusal during recompute: {refusal_reason}")
        assert merged is not None
        layout.validate_image(merged)
        return merged, rep

    # Expected refusal path — checked OUTSIDE the try/except so unexpected success ALWAYS fails!
    require(refused, f"{label}: UNEXPECTED ACCEPTANCE — combiner admitted a case that MUST refuse!")
    if expected_refusal_substr:
        require(
            expected_refusal_substr in refusal_reason,
            f"{label}: unrelated refusal reason {refusal_reason!r} (expected {expected_refusal_substr!r})",
        )
    if expected_conflict_block is not None:
        all_blocks: set[int] = set()
        for rngs in rep.get("conflicts", {}).values():
            for s, c in rngs:
                all_blocks.update(range(s, s + c))
        require(
            expected_conflict_block in all_blocks,
            f"{label}: expected conflict block {expected_conflict_block} not in {sorted(all_blocks)}",
        )
    rep["refusal_reason"] = refusal_reason
    return None, rep


def verify_live_run(
    run_dir: Path,
    *,
    require_live: bool = False,
    require_native: bool = True,
) -> dict:
    """Independently verify an M11.5 live Virtax (or local equivalent) run directory."""
    run_dir = Path(run_dir)
    summary_p = run_dir / "summary.json"
    ev_dir = run_dir / "evidence"
    if not summary_p.is_file() and (run_dir / "results" / "summary.json").is_file():
        run_dir = run_dir / "results"
        summary_p = run_dir / "summary.json"
        ev_dir = run_dir / "evidence"

    require(summary_p.is_file(), f"missing summary.json in {run_dir}")
    require(ev_dir.is_dir(), f"missing evidence/ in {run_dir}")

    summary = load(summary_p)
    require(summary.get("milestone") == "M11-live-virtax", f"unexpected milestone: {summary.get('milestone')!r}")
    require(summary.get("gate_passed") is True, "summary.gate_passed is not True")
    require(summary.get("false_refusals") == 0, f"non-zero false_refusals: {summary.get('false_refusals')}")
    require(summary.get("silent_mismatches") == 0, f"non-zero silent_mismatches: {summary.get('silent_mismatches')}")
    require(summary.get("claim_scope") == "native_secondary_volume", f"unexpected claim_scope: {summary.get('claim_scope')!r}")

    if require_live:
        require(summary.get("execution_mode") == "live_virtax_native_secondary",
                f"expected live_virtax_native_secondary, got {summary.get('execution_mode')!r}")
        require(summary.get("virtax_version") == "0.1.21", f"unexpected virtax_version: {summary.get('virtax_version')!r}")
        require(summary.get("topology", {}).get("storage_host"), "missing control/storage host report")

    if require_native:
        require(summary.get("filesystem_type") == "tributary_stable",
                f"expected filesystem_type='tributary_stable', got {summary.get('filesystem_type')!r}")
        require(bool(summary.get("driver_ko_sha256")) and len(summary["driver_ko_sha256"]) == 64, "missing driver_ko_sha256")
        require(summary.get("fuse_in_data_path") is False, "fuse_in_data_path must be False")

    # 1. Exact case set check (no missing cases!)
    cases = summary.get("cases", {})
    require(type(cases) is dict, "summary.cases must be dict")
    require(set(cases) == set(REQUIRED_LIVE_CASES), "wrong live case set")

    # 2. Parse event stream and point_map.json
    events_p = ev_dir / "events.jsonl"
    point_map_p = ev_dir / "point_map.json"
    require(events_p.is_file() and point_map_p.is_file(), "missing events.jsonl or point_map.json")
    events = [json.loads(line) for line in events_p.read_text(encoding="utf-8").splitlines() if line.strip()]
    point_map = load(point_map_p)

    # Check writer stop receipt & chronology
    stop_receipt = summary.get("writer_stop_receipt", "")
    w0_id = summary.get("writer_worker_instance_id", "")
    require(stop_receipt == f"TERMINATED-{w0_id}" and len(w0_id) >= 6,
            f"writer stop receipt mismatch: {stop_receipt!r} vs {w0_id!r}")

    # If external GCP creation/receipt files exist inside or alongside run_dir, bind them strictly!
    for w0_created_p in (
        run_dir / f"{summary.get('run_id', '')}-w0.created",
        run_dir.parent / f"{summary.get('run_id', '')}-w0.created",
    ):
        if w0_created_p.is_file():
            created_id = w0_created_p.read_text(encoding="utf-8").split()[0]
            require(created_id == w0_id, f"writer instance ID mismatch vs .created file: {w0_id} != {created_id}")
    for ext_receipt_p in (run_dir / "receipt", run_dir.parent / "receipt"):
        if ext_receipt_p.is_file():
            require(ext_receipt_p.read_text(encoding="utf-8").strip() == stop_receipt, "external receipt file mismatch")

    worker_down_events = [e for e in events if e.get("event") == "worker_down" and e.get("worker") == "worker-0"]
    require(len(worker_down_events) == 1, f"expected 1 worker_down event, found {len(worker_down_events)}")
    wd_ev = worker_down_events[0]
    require(wd_ev.get("dead") is True and wd_ev.get("receipt") == stop_receipt, "worker_down dead/receipt mismatch")
    worker_down_utc = wd_ev["t"]

    if require_live:
        from kernel.m11.tools.live_checks import check_events
        check_events(run_dir, summary, events, point_map, wd_ev, POSITIVE_CONSUMER_CASES)

    # 3. Load and verify common ancestor base image
    base_xz_p = ev_dir / "base.img.xz"
    require(base_xz_p.is_file(), "missing evidence/base.img.xz")
    base_bytes = lzma.decompress(base_xz_p.read_bytes())
    require(len(base_bytes) == layout.IMAGE_SIZE, f"bad base image size {len(base_bytes)}")
    base_sha = digest(base_bytes)
    base_cat = layout.validate_image(base_bytes, include_data=True)
    require(base_sha == summary.get("base_image_sha256"), "base image SHA-256 mismatch")

    # 4. Verify all workspace branch captures, uniqueness of receipts/machines/points/disks, and recompute merges!
    seen_receipt_shas: set[str] = set()
    seen_epoch_ids: set[str] = set()
    seen_branch_machines: set[str] = set()
    seen_branch_points: set[str] = set()
    seen_branch_disks: set[str] = set()
    seed_pt = point_map.get("seed_point_id")
    require(type(seed_pt) is str and len(seed_pt) > 0, "missing seed_point_id")

    reconstructed_images: dict[str, bytes] = {"arithmetic_base": base_bytes}
    recomputed_cases: dict[str, dict] = {}

    for ws_name in ("arithmetic", "unseen", "conflict", "cached_write_skew", "missing_trace", "mismatch"):
        ws_dir = ev_dir / "workspaces" / ws_name
        require(ws_dir.is_dir(), f"missing workspace evidence: {ws_name}")
        manifest = load(ws_dir / "manifest.json")
        combiner.manifest_ok(manifest)
        require(manifest["base_sha256"] == base_sha, f"{ws_name}: manifest base_sha256 mismatch")

        ws_pm = point_map.get("workspaces", {}).get(ws_name)
        require(type(ws_pm) is dict, f"missing point_map entry for {ws_name}")

        # Verify unseen names were selected STRICTLY AFTER both branch VMs were ready!
        if ws_name == "unseen":
            chosen = ws_pm.get("unseen_chosen_utc")
            _iso_lt(ws_pm["left"]["ready_utc"], chosen, "unseen left ready < chosen")
            _iso_lt(ws_pm["right"]["ready_utc"], chosen, "unseen right ready < chosen")

        branch_bytes: dict[str, bytes] = {}
        branch_receipts: dict[str, dict] = {}
        for side in ("left", "right"):
            sp = ws_pm[side]
            require(sp["worker"] == ("worker-0" if side == "left" else "worker-1"), f"{ws_name}.{side}: wrong worker")
            require(sp["parent_point_id"] == seed_pt, f"{ws_name}.{side}: wrong parent_point_id")
            for uniq_set, field_name in (
                (seen_branch_machines, "machine_id"),
                (seen_branch_points, "point_id"),
                (seen_branch_disks, "disk_id"),
            ):
                val = sp.get(field_name)
                require(type(val) is str and len(val) > 0, f"{ws_name}.{side}: missing {field_name}")
                require(val not in uniq_set, f"{ws_name}.{side}: duplicate {field_name} {val}")
                uniq_set.add(val)

            delta_p = ws_dir / f"{side}.delta.xz"
            require(delta_p.is_file(), f"{ws_name}.{side}: missing delta")
            raw_b = bytes(decode_block_delta(base_bytes, delta_p.read_bytes()))
            b_sha = digest(raw_b)
            layout.validate_image(raw_b)
            require(b_sha == sp["image_sha256"], f"{ws_name}.{side}: reconstructed image SHA != point_map")
            branch_bytes[side] = raw_b

            rec_p = ws_dir / f"{side}.receipt.json"
            if ws_name == "missing_trace" and side == "right":
                # Missing trace case intentionally has missing or incomplete right receipt!
                if rec_p.is_file():
                    rec = load(rec_p)
                    branch_receipts[side] = rec
                else:
                    branch_receipts[side] = None
                continue

            require(rec_p.is_file(), f"{ws_name}.{side}: missing receipt")
            rec_raw = rec_p.read_bytes()
            rec_sha = digest(rec_raw)
            require(rec_sha not in seen_receipt_shas, f"{ws_name}.{side}: duplicate receipt detected!")
            seen_receipt_shas.add(rec_sha)
            rec = load(rec_p)
            validate_receipt(rec, manifest, side, expected_image_sha=b_sha)
            require(rec["epoch_id"] not in seen_epoch_ids, f"{ws_name}.{side}: duplicate epoch_id {rec['epoch_id']}")
            seen_epoch_ids.add(rec["epoch_id"])
            require(rec["point_id"] == manifest["points"][side], f"{ws_name}.{side}: receipt point_id mismatch")
            if require_native:
                require(rec["recording_mode"] in ("native_uncached", "native_cached"),
                        f"{ws_name}.{side}: non-native recording_mode {rec['recording_mode']!r}")
                _check_native_mountinfo(rec["mount_policy"].get("mountinfo"), f"{ws_name}.{side}")
            branch_receipts[side] = rec

        if ws_name == "arithmetic":
            reconstructed_images["arithmetic_left"] = branch_bytes["left"]
            reconstructed_images["arithmetic_right"] = branch_bytes["right"]
            merged, rep = _recompute_expected_storage(
                base_bytes, branch_bytes["left"], branch_bytes["right"],
                manifest, branch_receipts["left"], branch_receipts["right"],
                expect_accept=True, label="arithmetic_merged",
            )
            assert merged is not None
            reconstructed_images["arithmetic_merged"] = bytes(merged)
            # Verify both branches actually contributed to merged catalog!
            m_cat = layout.validate_image(merged, include_data=True)
            l_cat = layout.validate_image(branch_bytes["left"], include_data=True)
            r_cat = layout.validate_image(branch_bytes["right"], include_data=True)
            require(m_cat.files["srv/app/calc.lua"].data == l_cat.files["srv/app/calc.lua"].data, "arithmetic: left edit missing")
            require(m_cat.files["etc/tributary/factor.conf"].data == r_cat.files["etc/tributary/factor.conf"].data, "arithmetic: right edit missing")
            recomputed_cases["arithmetic_merged"] = {"verdict": "accepted", "image_sha256": digest(merged)}

        elif ws_name == "unseen":
            merged, rep = _recompute_expected_storage(
                base_bytes, branch_bytes["left"], branch_bytes["right"],
                manifest, branch_receipts["left"], branch_receipts["right"],
                expect_accept=True, label="unseen_merged",
            )
            assert merged is not None
            reconstructed_images["unseen_merged"] = bytes(merged)
            o_in = cases["unseen_merged"].get("oracle_inputs", {})
            m_cat = layout.validate_image(merged, include_data=True)
            mod_path = f"srv/app/{o_in['mod_name']}.lua"
            cfg_path = f"etc/tributary/{o_in['cfg_name']}"
            require(mod_path in m_cat.files and cfg_path in m_cat.files, "unseen_merged missing dynamic files")
            if "obsolete_checked" in o_in:
                require("srv/app/obsolete.txt" not in m_cat.files, "unseen_merged retained deleted obsolete.txt")
            recomputed_cases["unseen_merged"] = {"verdict": "accepted", "image_sha256": digest(merged)}

        elif ws_name == "conflict":
            _, rep = _recompute_expected_storage(
                base_bytes, branch_bytes["left"], branch_bytes["right"],
                manifest, branch_receipts["left"], branch_receipts["right"],
                expect_accept=False, expected_refusal_substr="both_write",
                expected_conflict_block=1584, label="conflict",
            )
            require(cases["conflict"].get("storage_verdict") == "refused", "conflict case not refused")
            require(cases["conflict"].get("promotion_verdict") == "not_promoted", "conflict promoted!")
            require(cases["conflict"].get("published_disk_id") is None, "conflict must not publish a candidate!")
            recomputed_cases["conflict"] = {"verdict": "refused", "reason": rep["refusal_reason"]}

        elif ws_name == "cached_write_skew":
            _, rep = _recompute_expected_storage(
                base_bytes, branch_bytes["left"], branch_bytes["right"],
                manifest, branch_receipts["left"], branch_receipts["right"],
                expect_accept=False,
                expected_refusal_substr="left_writes_right_reads at block 14128, right_writes_left_reads at block 7488",
                expected_conflict_block=7488,
                label="cached_write_skew",
            )
            require(cases["cached_write_skew"].get("storage_verdict") == "refused", "cached_write_skew not refused")
            require(cases["cached_write_skew"].get("promotion_verdict") == "not_promoted", "cached_write_skew promoted!")
            require(cases["cached_write_skew"].get("published_disk_id") is None, "cached_write_skew published a candidate!")
            recomputed_cases["cached_write_skew"] = {"verdict": "refused", "reason": rep["refusal_reason"]}

        elif ws_name == "missing_trace":
            # Either missing receipt or incomplete receipt MUST fail before merge!
            refused = False
            reason = ""
            try:
                require(branch_receipts["right"] is not None, "missing trace: right")
                traces = {
                    "left": receipt_to_tracked_trace(branch_receipts["left"], manifest, "left", expected_image_sha=digest(branch_bytes["left"])),
                    "right": receipt_to_tracked_trace(branch_receipts["right"], manifest, "right", expected_image_sha=digest(branch_bytes["right"])),
                }
                combiner.combine_bytes(base_bytes, branch_bytes["left"], branch_bytes["right"], manifest, traces, {})
            except Refusal as exc:
                refused = True
                reason = str(exc)
            require(refused, "missing_trace: UNEXPECTED ACCEPTANCE!")
            require(
                any(k in reason.lower() for k in ("missing", "incomplete", "unknown")),
                f"missing_trace: unrelated refusal reason {reason!r}",
            )
            require(cases["missing_trace"].get("storage_verdict") == "refused", "missing_trace not refused")
            require(cases["missing_trace"].get("published_disk_id") is None, "missing_trace published a candidate!")
            recomputed_cases["missing_trace"] = {"verdict": "refused", "reason": reason}

        elif ws_name == "mismatch":
            merged, rep = _recompute_expected_storage(
                base_bytes, branch_bytes["left"], branch_bytes["right"],
                manifest, branch_receipts["left"], branch_receipts["right"],
                expect_accept=True, label="mismatch_merged",
            )
            assert merged is not None
            reconstructed_images["mismatch_merged"] = bytes(merged)
            recomputed_cases["mismatch_merged"] = {"verdict": "accepted", "image_sha256": digest(merged)}

    # 5. Verify all 6 consumers on worker-1 strictly AFTER worker_down_utc!
    seen_consumer_machines: set[str] = set()
    seen_consumer_boots: set[str] = set()
    seen_consumer_disks: set[str] = set()
    verified_consumers: dict[str, dict] = {}

    for cid in POSITIVE_CONSUMER_CASES:
        c = cases[cid]
        expected_img = reconstructed_images[cid]
        expected_sha = digest(expected_img)
        exp_cat = layout.validate_image(expected_img, include_data=True)
        require(c.get("image_sha256") == expected_sha, f"{cid}: summary image_sha256 != reconstructed {expected_sha}")

        cons = c.get("consumer")
        require(type(cons) is dict, f"{cid}: missing consumer record")
        prov = cons.get("provider", {})
        obs = cons.get("observation", {})

        # Chronology: consumer MUST start strictly AFTER worker-0 confirmed dead!
        _iso_lt(worker_down_utc, prov.get("started_utc", ""), f"{cid}: early reader before worker_down")
        require(prov.get("worker") == "worker-1", f"{cid}: consumer must run on worker-1")
        require(prov.get("pre_boot_verified_sha256") == expected_sha, f"{cid}: pre-boot readback digest mismatch")

        # Unique machine_id, boot_id, cloned data disk!
        for uniq_set, val, fname in (
            (seen_consumer_machines, prov.get("machine_id"), "machine_id"),
            (seen_consumer_boots, obs.get("boot_id"), "boot_id"),
            (seen_consumer_disks, prov.get("data_disk_id"), "data_disk_id"),
        ):
            require(type(val) is str and len(val) > 0, f"{cid}: missing consumer {fname}")
            require(val not in uniq_set, f"{cid}: duplicate consumer {fname} {val}")
            uniq_set.add(val)

        # Verify native read-only secondary volume mount & raw/payload digests!
        if require_native:
            _check_native_mountinfo(obs.get("mountinfo"), f"consumer.{cid}", require_ro=True)
            require(obs.get("fs_type") == "tributary_stable", f"{cid}: wrong consumer fs_type")
            require(obs.get("fuse_processes") == [], f"{cid}: FUSE process detected in consumer!")
        require(obs.get("raw_device_sha256") == expected_sha, f"{cid}: consumer raw device SHA mismatch (swapped disk!)")
        require(obs.get("device_bytes") == layout.IMAGE_SIZE, f"{cid}: consumer device size != 64 MiB")

        # Verify every observed payload file SHA-256 matches the reconstructed v1 catalog!
        obs_files = obs.get("payload_sha256s", {})
        exp_files = {k: v.payload_sha256 for k, v in exp_cat.files.items()}
        require(obs_files == exp_files, f"{cid}: consumer payload digests disagree with reconstructed catalog")

        # Independent application oracle checks!
        if cid == "arithmetic_base":
            require(obs.get("app_ok") is True and obs.get("app_result") == 12, f"{cid}: expected 12")
            require(c.get("promotion_verdict") == "control", f"{cid}: expected control")
        elif cid == "arithmetic_left":
            require(obs.get("app_ok") is True and obs.get("app_result") == 13, f"{cid}: expected 13")
            require(c.get("promotion_verdict") == "control", f"{cid}: expected control")
        elif cid == "arithmetic_right":
            require(obs.get("app_ok") is True and obs.get("app_result") == 24, f"{cid}: expected 24")
            require(c.get("promotion_verdict") == "control", f"{cid}: expected control")
        elif cid == "arithmetic_merged":
            require(obs.get("app_ok") is True and obs.get("app_result") == 25, f"{cid}: expected 25")
            require(c.get("promotion_verdict") == "promoted", f"{cid}: expected promoted")
        elif cid == "unseen_merged":
            o_in = c["oracle_inputs"]
            exp_val = 6 * o_in["factor"] + o_in["bias"]
            require(obs.get("app_ok") is True and obs.get("app_result") == exp_val,
                    f"{cid}: expected {exp_val}, got {obs.get('app_result')}")
            require(c.get("promotion_verdict") == "promoted", f"{cid}: expected promoted")
        elif cid == "mismatch_merged":
            require(obs.get("app_ok") is False and obs.get("exit_status") == 3,
                    f"{cid}: expected app_ok=False exit_status=3")
            require("positive factor required" in str(obs.get("app_error", "")),
                    f"{cid}: missing expected invariant error")
            require(c.get("promotion_verdict") == "quarantined", f"{cid}: mismatch MUST be quarantined")

        verified_consumers[cid] = {
            "image_sha256": expected_sha,
            "machine_id": prov["machine_id"],
            "boot_id": obs["boot_id"],
            "app_ok": obs.get("app_ok"),
            "app_result": obs.get("app_result"),
            "promotion_verdict": c["promotion_verdict"],
        }

    for name in ("conflict", "cached_write_skew", "missing_trace"):
        require(cases[name]["reason"] == recomputed_cases[name]["reason"]
                and cases[name]["promotion_verdict"] == "not_promoted"
                and "consumer" not in cases[name], f"{name}: refused case drift")

    # 6. Verify active target stayed at previous good promoted digest (unseen_merged), NOT mismatch_merged!
    unseen_sha = digest(reconstructed_images["unseen_merged"])
    require(summary.get("active_promoted_case") == "unseen_merged",
            f"active_promoted_case drifted: {summary.get('active_promoted_case')!r}")
    require(summary.get("active_promoted_sha256") == unseen_sha,
            "active_promoted_sha256 does not match previous verified good target unseen_merged!")

    return {
        "verified": True,
        "milestone": "M11-live-virtax",
        "run_id": summary.get("run_id"),
        "execution_mode": summary.get("execution_mode"),
        "claim_scope": summary.get("claim_scope"),
        "filesystem_type": summary.get("filesystem_type"),
        "driver_ko_sha256": summary.get("driver_ko_sha256"),
        "writer_stop_receipt": stop_receipt,
        "worker_down_utc": worker_down_utc,
        "cases_verified": len(REQUIRED_LIVE_CASES),
        "unique_consumer_boot_ids": len(seen_consumer_boots),
        "active_promoted_case": summary["active_promoted_case"],
        "active_promoted_sha256": unseen_sha,
        "consumers": verified_consumers,
        "refused_cases": {k: recomputed_cases[k] for k in ("conflict", "cached_write_skew", "missing_trace")},
    }

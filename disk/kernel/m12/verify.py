"""Verify the captured M12 guest runs. Run python3 -B disk/native.py from the repo root."""
from __future__ import annotations

import json
import lzma
from pathlib import Path
import re
import sys

_THIS = Path(__file__).resolve()
for _cand in (_THIS.parent, _THIS.parents[2] if len(_THIS.parents) >= 3 else _THIS.parent):
    if (_cand / "stable" / "combiner.py").is_file():
        ROOT_DIR = _cand
        break
else:
    ROOT_DIR = _THIS.parent

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from kernel.m12.tools.review import check_chain, check_boot, check_probe, check_bench
from device import BLOCK, Refusal, require
from merge import digest, load
from stable import combiner, layout
from kernel.m11.tools.codec import decode_block_delta, receipt_to_tracked_trace, validate_receipt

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


def _iso_lt(t1: str, t2: str, label: str) -> None:
    require(type(t1) is str and type(t2) is str and len(t1) >= 20 and len(t2) >= 20, f"{label}: malformed timestamps {t1!r}, {t2!r}")
    require(t1 < t2, f"{label}: chronological violation ({t1} is not before {t2})")


def _check_branch_mountinfo(mountinfo: str | None, label: str) -> None:
    require(type(mountinfo) is str and len(mountinfo) > 0, f"{label}: missing branch mountinfo")
    low = mountinfo.lower()
    for bad in ("fuse", "fuseblk", "pyfuse3", "fusectl"):
        require(bad not in low, f"{label}: FUSE attribution detected ({mountinfo!r})")
    require(" - tributary_stable " in mountinfo, f"{label}: mountinfo not native tributary_stable ({mountinfo!r})")


def _check_native_root_mountinfo(mountinfo: str | None, label: str) -> None:
    require(type(mountinfo) is str and len(mountinfo) > 0, f"{label}: missing root_mountinfo_line")
    low = mountinfo.lower()
    for bad in ("fuse", "fuseblk", "ext4", "erofs", "tmpfs", "overlay"):
        require(f" - {bad} " not in low, f"{label}: non-native root fstype ({mountinfo!r})")
    require(" - tributary_stable " in mountinfo, f"{label}: root is not tributary_stable ({mountinfo!r})")
    require("build_id=m12-ro-mmap-v1" in mountinfo, f"{label}: missing M12 driver build_id ({mountinfo!r})")
    parts = mountinfo.split(" ")
    require(len(parts) >= 6, f"{label}: malformed mountinfo")
    require(parts[3] == "/" and parts[4] == "/", f"{label}: not mounted at / ({mountinfo!r})")
    require("ro" in parts[5].split(","), f"{label}: root mount not read-only ({parts[5]!r})")


def _check_runtime_unmodified(base_bytes: bytes, img_bytes: bytes, label: str) -> None:
    eval_slot = layout.slot_for_name("srv/app/eval")
    s0 = (16 + 16 * eval_slot) * BLOCK
    s1 = s0 + 16 * BLOCK
    require(img_bytes[: 16 * BLOCK] == base_bytes[: 16 * BLOCK], f"{label}: immutable header blocks modified")
    require(img_bytes[s0:s1] == base_bytes[s0:s1], f"{label}: runtime slot srv/app/eval unexpectedly modified")


def _recompute_storage(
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
        _check_runtime_unmodified(base_bytes, bytes(merged), label)
        return merged, rep

    require(refused, f"{label}: UNEXPECTED ACCEPTANCE — combiner admitted a conflicting case!")
    if expected_refusal_substr:
        require(expected_refusal_substr in refusal_reason,
                f"{label}: unrelated refusal reason {refusal_reason!r} (expected {expected_refusal_substr!r})")
    if expected_conflict_block is not None:
        all_blocks: set[int] = set()
        for rngs in rep.get("conflicts", {}).values():
            for s, c in rngs:
                all_blocks.update(range(s, s + c))
        require(expected_conflict_block in all_blocks,
                f"{label}: expected conflict block {expected_conflict_block} not in {sorted(all_blocks)}")
    rep["refusal_reason"] = refusal_reason
    return None, rep


def verify_live_native_root(
    run_dir: Path,
    *,
    require_live: bool = False,
    require_native_root: bool = True,
) -> dict:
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
    require(summary.get("milestone") == "M12-live-virtax-native-root", f"unexpected milestone: {summary.get('milestone')!r}")
    require(summary.get("gate_passed") is True, "summary.gate_passed is not True")
    require(summary.get("false_refusals") == 0, f"non-zero false_refusals: {summary.get('false_refusals')}")
    require(summary.get("silent_mismatches") == 0, f"non-zero silent_mismatches: {summary.get('silent_mismatches')}")
    require(summary.get("fuse_in_data_path") is False, "fuse_in_data_path must be False")
    require(summary.get("ext4_conversion_used") is False, "ext4_conversion_used must be False")
    classification = summary.get("classification")
    require(classification in ("stock-pass", "custom-route-pass", "local-only"),
            f"invalid classification: {classification!r}")

    if require_live:
        require(classification in ("stock-pass", "custom-route-pass"),
                f"live requirement not met by classification={classification!r}")
        require(summary.get("execution_mode") == "live_virtax_efi_custom_kernel_native_root",
                f"unexpected execution_mode: {summary.get('execution_mode')!r}")
        require(summary.get("virtax_version") == "0.1.21", f"unexpected virtax_version: {summary.get('virtax_version')!r}")
        require(bool(summary.get("topology", {}).get("storage_host")), "missing storage_host disclosure")

    if require_native_root:
        require(summary.get("filesystem_type") == "tributary_stable", "wrong filesystem_type")
        require(summary.get("driver_build_id") == "m12-ro-mmap-v1", "missing M12 driver_build_id")
        require(bool(summary.get("bootx64_efi_sha256")) and len(summary["bootx64_efi_sha256"]) == 64, "missing bootx64_efi_sha256")
        require(bool(summary.get("esp_bootstrap_sha256")) and len(summary["esp_bootstrap_sha256"]) == 64, "missing esp_bootstrap_sha256")
        require(bool(summary.get("eval_sha256")) and len(summary["eval_sha256"]) == 64, "missing eval_sha256")
        require(0 < int(summary.get("eval_size_bytes", 0)) <= layout.MAX_PAYLOAD_BYTES, "eval exceeds v1 61,440 B cap")

    cases = summary.get("cases", {})
    require(type(cases) is dict, "summary.cases must be dict")
    require(set(cases) == set(REQUIRED_LIVE_CASES), "wrong set of live cases")

    events_p = ev_dir / "events.jsonl"
    point_map_p = ev_dir / "point_map.json"
    require(events_p.is_file() and point_map_p.is_file(), "missing events.jsonl or point_map.json")
    events = [json.loads(line) for line in events_p.read_text(encoding="utf-8").splitlines() if line.strip()]
    point_map = load(point_map_p)

    # Bind writer stop receipt & chronology
    stop_receipt = summary.get("writer_stop_receipt", "")
    w0_id = summary.get("writer_worker_instance_id", "")
    require(stop_receipt == f"TERMINATED-{w0_id}" and len(w0_id) >= 6,
            f"writer stop receipt mismatch: {stop_receipt!r} vs {w0_id!r}")
    for w0_created_p in (
        run_dir / f"{summary.get('run_id', '')}-w0.created",
        run_dir.parent / f"{summary.get('run_id', '')}-w0.created",
    ):
        if w0_created_p.is_file():
            created_id = w0_created_p.read_text(encoding="utf-8").split()[0]
            require(created_id == w0_id, f"writer instance ID mismatch vs .created: {w0_id} != {created_id}")
    for ext_receipt_p in (run_dir / "receipt", run_dir.parent / "receipt"):
        if ext_receipt_p.is_file():
            require(ext_receipt_p.read_text(encoding="utf-8").strip() == stop_receipt, "external receipt mismatch")

    wd_events = [e for e in events if e.get("event") == "worker_down" and e.get("worker") == "worker-0"]
    require(len(wd_events) == 1 and wd_events[0].get("dead") is True and wd_events[0].get("receipt") == stop_receipt,
            "invalid worker_down event")
    worker_down_utc = wd_events[0]["t"]

    if require_live:
        check_chain(run_dir, summary, point_map, events, worker_down_utc, POSITIVE_CONSUMER_CASES)

    # Verify base ancestor image & embedded eval binary
    base_xz_p = ev_dir / "base.img.xz"
    require(base_xz_p.is_file(), "missing evidence/base.img.xz")
    base_bytes = lzma.decompress(base_xz_p.read_bytes())
    require(len(base_bytes) == layout.IMAGE_SIZE, f"bad base size {len(base_bytes)}")
    base_sha = digest(base_bytes)
    base_cat = layout.validate_image(base_bytes, include_data=True)
    require(base_sha == summary.get("base_image_sha256"), "base image SHA-256 mismatch")
    require("srv/app/eval" in base_cat.files, "base image missing /srv/app/eval")
    eval_sha = base_cat.files["srv/app/eval"].payload_sha256
    require(eval_sha == summary.get("eval_sha256"), "eval_sha256 disagrees with base image catalog")
    require(len(base_cat.files["srv/app/eval"].data) <= layout.MAX_PAYLOAD_BYTES, "eval exceeds v1 cap")

    seed_pt = point_map.get("seed_point_id")
    seed_boot_disk_id = summary.get("seed_boot_disk_id")
    require(type(seed_pt) is str and len(seed_pt) > 0, "missing seed_point_id")
    require(type(seed_boot_disk_id) is str and len(seed_boot_disk_id) > 0, "missing seed_boot_disk_id")

    seen_receipt_shas: set[str] = set()
    seen_epoch_ids: set[str] = set()
    seen_branch_machines: set[str] = set()
    seen_branch_points: set[str] = set()
    seen_branch_disks: set[str] = set()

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
        if ws_name == "unseen":
            chosen = ws_pm.get("unseen_chosen_utc")
            _iso_lt(ws_pm["left"]["ready_utc"], chosen, "unseen left ready < chosen")
            _iso_lt(ws_pm["right"]["ready_utc"], chosen, "unseen right ready < chosen")

        branch_bytes: dict[str, bytes] = {}
        branch_receipts: dict[str, dict | None] = {}
        for side in ("left", "right"):
            sp = ws_pm[side]
            require(sp["worker"] == ("worker-0" if side == "left" else "worker-1"), f"{ws_name}.{side}: wrong worker")
            require(sp["parent_point_id"] == seed_pt, f"{ws_name}.{side}: wrong parent_point_id")
            for uniq_set, fname in (
                (seen_branch_machines, "machine_id"),
                (seen_branch_points, "point_id"),
                (seen_branch_disks, "disk_id"),
            ):
                val = sp.get(fname)
                require(type(val) is str and len(val) > 0 and val not in uniq_set, f"{ws_name}.{side}: bad/dup {fname}")
                uniq_set.add(val)

            raw_b = bytes(decode_block_delta(base_bytes, (ws_dir / f"{side}.delta.xz").read_bytes()))
            b_sha = digest(raw_b)
            layout.validate_image(raw_b)
            _check_runtime_unmodified(base_bytes, raw_b, f"{ws_name}.{side}")
            require(b_sha == sp["image_sha256"], f"{ws_name}.{side}: reconstructed SHA != point_map")
            branch_bytes[side] = raw_b

            # Bind branch seal & fetch events
            require(any(
                e.get("sealed_native_branch") == ws_name and e.get("side") == side
                and e.get("point") == sp["point_id"] and e.get("image_sha256") == b_sha
                for e in events
            ), f"{ws_name}.{side}: missing sealed_native_branch event")
            require(any(
                e.get("received") == f"{ws_name}_{side}" and e.get("from") == sp["disk_id"]
                and e.get("digest") == b_sha
                for e in events
            ), f"{ws_name}.{side}: missing received transfer event")

            rec_p = ws_dir / f"{side}.receipt.json"
            if ws_name == "missing_trace" and side == "right":
                branch_receipts[side] = load(rec_p) if rec_p.is_file() else None
                continue

            require(rec_p.is_file(), f"{ws_name}.{side}: missing receipt")
            rec_sha = digest(rec_p.read_bytes())
            require(rec_sha not in seen_receipt_shas, f"{ws_name}.{side}: duplicate receipt")
            seen_receipt_shas.add(rec_sha)
            rec = load(rec_p)
            validate_receipt(rec, manifest, side, expected_image_sha=b_sha)
            require(rec["epoch_id"] not in seen_epoch_ids, f"{ws_name}.{side}: duplicate epoch_id")
            seen_epoch_ids.add(rec["epoch_id"])
            require(rec["recording_mode"] in ("native_uncached", "native_cached"), f"{ws_name}.{side}: non-native mode")
            _check_branch_mountinfo(rec["mount_policy"].get("mountinfo"), f"{ws_name}.{side}")
            branch_receipts[side] = rec

        if ws_name == "arithmetic":
            reconstructed_images["arithmetic_left"] = branch_bytes["left"]
            reconstructed_images["arithmetic_right"] = branch_bytes["right"]
            merged, _ = _recompute_storage(
                base_bytes, branch_bytes["left"], branch_bytes["right"],
                manifest, branch_receipts["left"], branch_receipts["right"],
                expect_accept=True, label="arithmetic_merged",
            )
            assert merged is not None
            reconstructed_images["arithmetic_merged"] = bytes(merged)
            m_cat = layout.validate_image(merged, include_data=True)
            l_cat = layout.validate_image(branch_bytes["left"], include_data=True)
            r_cat = layout.validate_image(branch_bytes["right"], include_data=True)
            require(m_cat.files["srv/app/calc.expr"].data == l_cat.files["srv/app/calc.expr"].data, "left edit missing")
            require(m_cat.files["etc/tributary/factor.conf"].data == r_cat.files["etc/tributary/factor.conf"].data, "right edit missing")
            recomputed_cases["arithmetic_merged"] = {"verdict": "accepted", "image_sha256": digest(merged)}

        elif ws_name == "unseen":
            merged, _ = _recompute_storage(
                base_bytes, branch_bytes["left"], branch_bytes["right"],
                manifest, branch_receipts["left"], branch_receipts["right"],
                expect_accept=True, label="unseen_merged",
            )
            assert merged is not None
            reconstructed_images["unseen_merged"] = bytes(merged)
            o_in = cases["unseen_merged"].get("oracle_inputs", {})
            m_cat = layout.validate_image(merged, include_data=True)
            require(f"srv/app/{o_in['mod_name']}.expr" in m_cat.files, "unseen_merged missing expr")
            require(f"etc/tributary/{o_in['cfg_name']}" in m_cat.files, "unseen_merged missing cfg")
            require("srv/app/obsolete.txt" not in m_cat.files, "unseen_merged retained deleted obsolete.txt")
            recomputed_cases["unseen_merged"] = {"verdict": "accepted", "image_sha256": digest(merged)}

        elif ws_name == "conflict":
            _, rep = _recompute_storage(
                base_bytes, branch_bytes["left"], branch_bytes["right"],
                manifest, branch_receipts["left"], branch_receipts["right"],
                expect_accept=False, expected_refusal_substr="both_write",
                expected_conflict_block=1584, label="conflict",
            )
            require(cases["conflict"].get("storage_verdict") == "refused", "conflict not refused")
            require(cases["conflict"].get("promotion_verdict") == "not_promoted", "conflict promoted")
            require(cases["conflict"].get("published_disk_id") is None, "conflict published candidate")
            recomputed_cases["conflict"] = {"verdict": "refused", "reason": rep["refusal_reason"]}

        elif ws_name == "cached_write_skew":
            _, rep = _recompute_storage(
                base_bytes, branch_bytes["left"], branch_bytes["right"],
                manifest, branch_receipts["left"], branch_receipts["right"],
                expect_accept=False,
                expected_refusal_substr="left_writes_right_reads at block 14128, right_writes_left_reads at block 7488",
                expected_conflict_block=7488,
                label="cached_write_skew",
            )
            require(cases["cached_write_skew"].get("storage_verdict") == "refused", "cached_write_skew not refused")
            require(cases["cached_write_skew"].get("promotion_verdict") == "not_promoted", "cached_write_skew promoted")
            require(cases["cached_write_skew"].get("published_disk_id") is None, "cached_write_skew published candidate")
            recomputed_cases["cached_write_skew"] = {"verdict": "refused", "reason": rep["refusal_reason"]}

        elif ws_name == "missing_trace":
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
            require(any(k in reason.lower() for k in ("missing", "incomplete", "unknown")), f"unrelated reason {reason!r}")
            require(cases["missing_trace"].get("storage_verdict") == "refused", "missing_trace not refused")
            require(cases["missing_trace"].get("published_disk_id") is None, "missing_trace published candidate")
            recomputed_cases["missing_trace"] = {"verdict": "refused", "reason": reason}

        elif ws_name == "mismatch":
            merged, _ = _recompute_storage(
                base_bytes, branch_bytes["left"], branch_bytes["right"],
                manifest, branch_receipts["left"], branch_receipts["right"],
                expect_accept=True, label="mismatch_merged",
            )
            assert merged is not None
            reconstructed_images["mismatch_merged"] = bytes(merged)
            recomputed_cases["mismatch_merged"] = {"verdict": "accepted", "image_sha256": digest(merged)}

    # Verify all 6 cold EFI native-root consumers on worker-1 strictly AFTER worker-0 death!
    seen_cons_machines: set[str] = set()
    seen_cons_boots: set[str] = set()
    seen_cons_roots: set[str] = set()
    seen_cons_esps: set[str] = set()
    verified_consumers: dict[str, dict] = {}

    for cid in POSITIVE_CONSUMER_CASES:
        c = cases[cid]
        expected_img = reconstructed_images[cid]
        expected_sha = digest(expected_img)
        exp_cat = layout.validate_image(expected_img, include_data=True)
        require(c.get("image_sha256") == expected_sha, f"{cid}: image_sha256 != reconstructed {expected_sha}")

        cons = c.get("consumer")
        require(type(cons) is dict, f"{cid}: missing consumer record")
        prov = cons.get("provider", {})
        rec = cons.get("boot_record", {})

        # Bind raw saved boot console transcript!
        blog_p = ev_dir / "boot_logs" / f"{cid}.log"
        require(blog_p.is_file(), f"{cid}: missing evidence/boot_logs/{cid}.log")
        blog_txt = blog_p.read_text(encoding="utf-8", errors="replace").replace("\r", "")
        m_rec = re.search(r"M12_BOOT_RECORD_BEGIN\n(\{.*?\})\nM12_BOOT_RECORD_END", blog_txt, re.S)
        require(m_rec is not None, f"{cid}: missing boot record markers in raw console log")
        log_rec = json.loads(m_rec.group(1))
        if require_live:
            check_boot(log_rec, blog_txt, summary["eval_size_bytes"], live=True)
        require(log_rec == rec, f"{cid}: summary boot_record disagrees with raw console log!")

        # Chronology & worker isolation
        _iso_lt(worker_down_utc, prov.get("started_utc", ""), f"{cid}: premature reader before worker_down")
        require(prov.get("worker") == "worker-1", f"{cid}: consumer must run on worker-1")
        require(prov.get("boot_kind") == "efi", f"{cid}: consumer boot_kind must be efi")
        require(prov.get("post_start_attachments") == [], f"{cid}: post_start_attachments must be empty")
        require(cons.get("console_capture_mode") == "virtax_machine_console_readonly_no_exec",
                f"{cid}: unexpected console capture mode")
        require(prov.get("pre_boot_verified_sha256") == expected_sha, f"{cid}: pre_boot_verified_sha256 mismatch")
        require(prov.get("esp_sha256") == summary.get("esp_bootstrap_sha256"), f"{cid}: esp_sha256 mismatch")
        require(prov.get("bootx64_efi_sha256") == summary.get("bootx64_efi_sha256"), f"{cid}: bootx64_efi_sha256 mismatch")

        # Reject seed-root substitution!
        require(prov.get("native_root_disk_id") != seed_boot_disk_id, f"{cid}: seed-root substitution detected!")
        require(prov.get("esp_disk_id") != seed_boot_disk_id, f"{cid}: seed-boot disk reused as ESP!")
        devs = prov.get("devices", [])
        require(len(devs) == 2, f"{cid}: expected exactly 2 devices [esp, native root], got {len(devs)}")
        require(any(d.get("disk") == prov.get("native_root_disk_id") for d in devs), f"{cid}: native_root_disk_id absent from devices")
        require(any(d.get("disk") == prov.get("esp_disk_id") and d.get("boot") is True for d in devs), f"{cid}: esp_disk_id not boot device")

        # Unique IDs across all 6 consumers
        for uniq_set, val, fname in (
            (seen_cons_machines, prov.get("machine_id"), "machine_id"),
            (seen_cons_boots, rec.get("boot_id"), "boot_id"),
            (seen_cons_roots, prov.get("native_root_disk_id"), "native_root_disk_id"),
            (seen_cons_esps, prov.get("esp_disk_id"), "esp_disk_id"),
        ):
            require(type(val) is str and len(val) > 0 and val not in uniq_set, f"{cid}: missing/duplicate {fname}")
            uniq_set.add(val)

        # Bind pre-boot & consumer events in events.jsonl
        require(any(
            e.get("pre_boot_verified") == cid and e.get("sha256") == expected_sha and e.get("worker") == "worker-1"
            for e in events
        ), f"{cid}: missing pre_boot_verified event")
        require(any(
            e.get("cold_boot_native_root_verified") == cid
            and e.get("machine_id") == prov["machine_id"]
            and e.get("boot_id") == rec["boot_id"]
            for e in events
        ), f"{cid}: missing cold_boot_native_root_verified event")

        # Strict native root proof inside PID 1 boot record!
        require(rec.get("pid") == 1 and rec.get("pid1_comm") == "eval", f"{cid}: eval did not run as PID 1")
        require(rec.get("root_fs_magic") == "0x54524942" and rec.get("root_fs_magic_is_trib") is True,
                f"{cid}: root fs magic is not 0x54524942")
        _check_native_root_mountinfo(rec.get("root_mountinfo_line"), f"consumer.{cid}")
        require(rec.get("exe_realpath") == "/srv/app/eval", f"{cid}: exe_realpath != /srv/app/eval (tmpfs/host copy?)")
        require(rec.get("exe_sha256") == eval_sha, f"{cid}: exe_sha256 mismatch")
        rdev = rec.get("root_dev")
        require(type(rdev) is str and ":" in rdev and not rdev.startswith("-1"), f"{cid}: invalid root_dev {rdev!r}")
        for df in ("exe_dev", "srv_app_dev", "etc_tributary_dev", "expr_dev", "config_dev"):
            require(rec.get(df) == rdev, f"{cid}: {df}={rec.get(df)!r} != root_dev={rdev!r} (bind mount or second disk!)")
        require(rec.get("ro_enforced") is True, f"{cid}: root not read-only")
        require(rec.get("shared_mmap_refused") is True, f"{cid}: MAP_SHARED not refused on RO root")

        # Verify every observed payload file under /srv/app & /etc/tributary matches reconstructed v1 catalog!
        obs_pay = rec.get("observed_payload", {})
        exp_pay = {
            k: v for k, v in exp_cat.files.items()
            if k.startswith(("srv/app/", "etc/tributary/"))
        }
        require(set(obs_pay.keys()) == set(exp_pay.keys()),
                f"{cid}: payload file set mismatch {sorted(obs_pay)} != {sorted(exp_pay)}")
        for rel, entry in exp_pay.items():
            o = obs_pay[rel]
            require(o.get("sha256") == entry.payload_sha256, f"{cid}: payload sha256 mismatch on {rel}")
            require(o.get("size") == entry.size, f"{cid}: payload size mismatch on {rel}")
            require(o.get("mode") == entry.mode, f"{cid}: mode mismatch on {rel}")
            require(o.get("uid") == entry.uid and o.get("gid") == entry.gid, f"{cid}: uid/gid mismatch on {rel}")
            require(o.get("dev") == rdev, f"{cid}: file {rel} not on native root_dev {rdev}")

        # Independent application oracle checks
        if cid == "arithmetic_base":
            require(rec.get("app_ok") is True and rec["app_result"]["result"] == 12, f"{cid}: expected 12")
            require(c.get("promotion_verdict") == "control", f"{cid}: expected control")
        elif cid == "arithmetic_left":
            require(rec.get("app_ok") is True and rec["app_result"]["result"] == 13, f"{cid}: expected 13")
            require(c.get("promotion_verdict") == "control", f"{cid}: expected control")
        elif cid == "arithmetic_right":
            require(rec.get("app_ok") is True and rec["app_result"]["result"] == 24, f"{cid}: expected 24")
            require(c.get("promotion_verdict") == "control", f"{cid}: expected control")
        elif cid == "arithmetic_merged":
            require(rec.get("app_ok") is True and rec["app_result"]["result"] == 25, f"{cid}: expected 25")
            require(c.get("promotion_verdict") == "promoted", f"{cid}: expected promoted")
        elif cid == "unseen_merged":
            o_in = c["oracle_inputs"]
            exp_val = 6 * o_in["factor"] + o_in["bias"]
            require(rec.get("app_ok") is True and rec["app_result"]["result"] == exp_val, f"{cid}: expected {exp_val}")
            require(rec["app_result"]["module"] == o_in["mod_name"], f"{cid}: wrong module")
            require(rec["app_result"]["config_file"] == o_in["cfg_name"], f"{cid}: wrong config_file")
            require(rec["app_result"]["obsolete_absent"] is True, f"{cid}: obsolete.txt still present")
            require(c.get("promotion_verdict") == "promoted", f"{cid}: expected promoted")
        elif cid == "mismatch_merged":
            require(rec.get("app_ok") is False and rec.get("exit_status") == 3, f"{cid}: expected exit 3 failure")
            require("positive factor required" in str(rec.get("app_error", "")), f"{cid}: missing invariant error")
            require(c.get("promotion_verdict") == "quarantined", f"{cid}: mismatch MUST be quarantined")

        verified_consumers[cid] = {
            "image_sha256": expected_sha,
            "machine_id": prov["machine_id"],
            "boot_id": rec["boot_id"],
            "root_dev": rdev,
            "root_fs_magic": rec["root_fs_magic"],
            "app_ok": rec["app_ok"],
            "app_result": rec["app_result"]["result"] if rec["app_ok"] else None,
            "promotion_verdict": c["promotion_verdict"],
        }

    for name in ("conflict", "cached_write_skew", "missing_trace"):
        require(cases[name]["reason"] == recomputed_cases[name]["reason"]
                and cases[name]["promotion_verdict"] == "not_promoted"
                and "consumer" not in cases[name], "negative case drift")

    # Verify active target stayed at unseen_merged (not overwritten by quarantined mismatch_merged!)
    unseen_sha = digest(reconstructed_images["unseen_merged"])
    require(summary.get("active_promoted_case") == "unseen_merged", "active_promoted_case drifted")
    require(summary.get("active_promoted_sha256") == unseen_sha, "active_promoted_sha256 mismatch")

    return {
        "verified": True,
        "milestone": "M12-live-virtax-native-root",
        "classification": classification,
        "execution_mode": summary.get("execution_mode"),
        "claim_scope": summary.get("claim_scope"),
        "driver_build_id": summary.get("driver_build_id"),
        "bootx64_efi_sha256": summary.get("bootx64_efi_sha256"),
        "esp_bootstrap_sha256": summary.get("esp_bootstrap_sha256"),
        "eval_sha256": eval_sha,
        "writer_stop_receipt": stop_receipt,
        "worker_down_utc": worker_down_utc,
        "cases_verified": len(REQUIRED_LIVE_CASES),
        "unique_consumer_boot_ids": len(seen_cons_boots),
        "active_promoted_case": summary["active_promoted_case"],
        "active_promoted_sha256": unseen_sha,
        "consumers": verified_consumers,
        "refused_cases": {k: recomputed_cases[k] for k in ("conflict", "cached_write_skew", "missing_trace")},
    }

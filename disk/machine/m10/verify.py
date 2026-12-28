#!/usr/bin/env python3
"""Dependency-free offline verifier for M10 (both local gate and live Virtax single-disk boot).

Works on macOS and Linux using Python 3.11+ stdlib only (AST-verified zero FUSE/cloud imports).
Reconstructs every 64 MiB ext4 image from `base_img.xz` + lossless 4 KiB block deltas, verifies
raw image SHA-256, parses every ext4 image read-only with `Ext4Image`, replays every v2 merge
read-only via `merge_roots(..., expected_root=...)`, checks independent oracle outputs, and
for live Virtax runs strictly validates all M10.2 / M10.3 provenance, stop-receipt, single-disk,
sole-boot-source, unique-boot-ID, and time-ordering invariants.
"""
import argparse
import ast
import json
import lzma
from pathlib import Path
import re
import struct
import sys

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal, require
from merge import digest, encode
from machine.m10.assemble import DECLARED_SUBTREES, verify_runtime_template
from machine.m10.ext4_inspect import BLOCK_SIZE, Ext4Image, IMAGE_SIZE, sha256_hex
from v2.branch import _sealed_history, load_manifest
from v2.checker import verify_root
from v2.merger import merge_roots
from v2.store import ChunkStore

REQUIRED_CASES = (
    "arithmetic_base",
    "arithmetic_left",
    "arithmetic_right",
    "arithmetic_merged",
    "unseen_merged",
    "conflict",
    "mismatch_merged",
)
BOOTED_CASES = (
    "arithmetic_base",
    "arithmetic_left",
    "arithmetic_right",
    "arithmetic_merged",
    "unseen_merged",
    "mismatch_merged",
)


def _assert_no_fuse(path: Path) -> None:
    tree = ast.parse(path.read_text())
    for n in ast.walk(tree):
        if isinstance(n, ast.Import):
            for a in n.names:
                require(a.name not in ("pyfuse3", "trio", "fuse"), f"forbidden FUSE import: {a.name}")
        elif isinstance(n, ast.ImportFrom):
            require(n.module not in ("pyfuse3", "trio", "fuse"), f"forbidden FUSE import: {n.module}")


def reconstruct_image(base_bytes: bytes, delta_xz: Path | None) -> bytes:
    require(len(base_bytes) == IMAGE_SIZE, "invalid base ext4 image size")
    if delta_xz is None:
        return base_bytes
    require(delta_xz.is_file(), f"missing block delta: {delta_xz}")
    delta = lzma.decompress(delta_xz.read_bytes())
    require(len(delta) % (4 + BLOCK_SIZE) == 0, f"truncated block delta: {delta_xz}")
    out = bytearray(base_bytes)
    prev = -1
    total_blocks = IMAGE_SIZE // BLOCK_SIZE
    for i in range(0, len(delta), 4 + BLOCK_SIZE):
        blk = struct.unpack_from("<I", delta, i)[0]
        require(prev < blk < total_blocks, f"bad delta block index {blk}")
        out[blk * BLOCK_SIZE : (blk + 1) * BLOCK_SIZE] = delta[i + 4 : i + 4 + BLOCK_SIZE]
        prev = blk
    return bytes(out)


def _in_declared(rel: str) -> bool:
    return any(rel == s or rel.startswith(s + "/") for s in DECLARED_SUBTREES)


def _compute_oracle(case_id: str, case_meta: dict) -> dict:
    """Compute independent expected outcome strictly from pre-registered inputs (never trusting guest!)."""
    if case_id == "arithmetic_base":
        return {"app_ok": True, "exit_status": 0, "result": 12, "module": "calc", "config_file": "factor.conf", "obsolete_absent": False}
    if case_id == "arithmetic_left":
        return {"app_ok": True, "exit_status": 0, "result": 13, "module": "calc", "config_file": "factor.conf", "obsolete_absent": False}
    if case_id == "arithmetic_right":
        return {"app_ok": True, "exit_status": 0, "result": 24, "module": "calc", "config_file": "factor.conf", "obsolete_absent": False}
    if case_id == "arithmetic_merged":
        return {"app_ok": True, "exit_status": 0, "result": 25, "module": "calc", "config_file": "factor.conf", "obsolete_absent": False}
    if case_id == "unseen_merged":
        oi = case_meta["oracle_inputs"]
        return {
            "app_ok": True,
            "exit_status": 0,
            "result": 6 * int(oi["factor"]) + int(oi["bias"]),
            "module": oi["mod_name"],
            "config_file": oi["cfg_name"],
            "label": oi["label"],
            "obsolete_absent": True,
        }
    if case_id == "mismatch_merged":
        return {"app_ok": False, "exit_status": 3, "error_substring": "positive factor required"}
    raise Refusal(f"unknown oracle case: {case_id}")


def _verify_v2_and_ext4(
    ws_dir: Path,
    role: str,
    asm_meta: dict,
    tmpl_meta: dict,
    raw_img: bytes,
    boot_rec: dict,
) -> Ext4Image:
    """Replay v2 merge read-only, inspect reconstructed ext4 image, and correlate with guest boot record."""
    manifest = load_manifest(ws_dir)
    store = ChunkStore(ws_dir / "store", chunk_size=manifest["chunk_size"], sync_chunks=False)
    base_sha = manifest["base_root_sha256"]
    verify_root(store, base_sha, verify_chunk_bytes=True)

    require(asm_meta["base_root_sha256"] == base_sha, "assembly ancestor mismatch")
    if role == "merged":
        l_sha, l_tr = _sealed_history(ws_dir, "left", manifest)
        r_sha, r_tr = _sealed_history(ws_dir, "right", manifest)
        require(asm_meta["left_root_sha256"] == l_sha and asm_meta["right_root_sha256"] == r_sha
                and asm_meta["input_traces"] == {"left": digest(encode(l_tr)), "right": digest(encode(r_tr))},
                "assembly branch evidence mismatch")
        rep = {}
        recomputed = merge_roots(
            store, manifest, l_sha, r_sha, l_tr, r_tr, rep,
            verify_chunks=True, expected_root=asm_meta["v2_root_sha256"],
        )
        require(recomputed == asm_meta["v2_root_sha256"], "read-only merge replay digest mismatch")
        target_root = recomputed
    elif role == "base":
        require(asm_meta["v2_root_sha256"] == base_sha, "base root mismatch")
        target_root = base_sha
    else:
        b_sha, _ = _sealed_history(ws_dir, role, manifest)
        require(b_sha == asm_meta["v2_root_sha256"], f"{role} branch root mismatch")
        target_root = b_sha

    v2_chk = verify_root(store, target_root, verify_chunk_bytes=True)

    # Check raw 64 MiB disk digest strictly outside image
    require(sha256_hex(raw_img) == asm_meta["image_sha256"], "reconstructed 64 MiB image SHA-256 mismatch")

    # Independently parse ext4 filesystem
    img = Ext4Image(raw_img)
    require(img.fs_uuid == asm_meta["fs_uuid"], "ext4 superblock UUID mismatch")
    require(img.entries["box"]["sha256"] == tmpl_meta["box_sha256"], "ext4 /box digest mismatch")
    require(img.entries["opt/m10/runner.lua"]["sha256"] == tmpl_meta["runner_sha256"], "ext4 runner.lua mismatch")
    require(img.entries["opt/m10/LUA-LICENSE.txt"]["sha256"] == tmpl_meta["license_sha256"], "ext4 license mismatch")

    prov = json.loads(img.read_file("etc/m10-provenance.json"))
    require(prov == asm_meta["provenance"] and
            img.entries["etc/m10-provenance.json"]["sha256"] == asm_meta["provenance_sha256"]
            == boot_rec["provenance_sha256"], "provenance bytes differ")
    for key in ("role", "run_id", "run_nonce", "case_id", "base_root_sha256",
                "left_root_sha256", "right_root_sha256"):
        require(asm_meta[key] == prov[key], f"embedded {key} mismatch")
    require(prov["v2_root_sha256"] == target_root, "embedded provenance v2 root mismatch")
    require(prov["fs_uuid"] == asm_meta["fs_uuid"], "embedded provenance UUID mismatch")
    require(prov["runtime_template_sha256"] == tmpl_meta["runtime_template_sha256"], "embedded provenance template mismatch")

    # Exact 1-to-1 comparison of ext4 declared subtrees vs v2 catalog (including deleted paths!)
    ext4_decl = {p: e for p, e in img.entries.items() if _in_declared(p)}
    v2_decl = {p: m for p, m in v2_chk.paths.items() if _in_declared(p)}
    require(set(ext4_decl) == set(v2_decl), f"ext4 declared tree differs from v2 catalog")
    for rel, vm in v2_decl.items():
        em = ext4_decl[rel]
        require(em["kind"] == vm["kind"] and em["mode"] == vm["mode"] and em["uid"] == vm["uid"] and em["gid"] == vm["gid"],
                f"ext4 metadata mismatch on {rel}")
        if vm["kind"] == "file":
            require(em["size"] == vm["size"] and em["sha256"] == vm["content_sha256"], f"ext4 file bytes mismatch on {rel}")

    # Correlate early guest boot record with ext4 & v2 provenance!
    require(boot_rec.get("schema") == "m10-boot-record-v1", "bad boot record schema")
    require(boot_rec.get("v2_root_sha256") == target_root, "guest boot record v2 root mismatch")
    require(boot_rec.get("fs_uuid") == asm_meta["fs_uuid"], "guest boot record fs_uuid mismatch")
    require(boot_rec.get("runtime_template_sha256") == tmpl_meta["runtime_template_sha256"], "guest template digest mismatch")
    require(boot_rec.get("runner_sha256") == tmpl_meta["runner_sha256"], "guest runner_sha256 mismatch")
    require(boot_rec.get("box_sha256") == tmpl_meta["box_sha256"], "guest box_sha256 mismatch")
    require(boot_rec.get("root_dev") == boot_rec.get("srv_app_dev") == boot_rec.get("etc_tributary_dev"),
            "declared application subtrees did not resolve to the root device!")
    require(boot_rec.get("srv_app_mount", {}).get("mount_point") == "/", "srv/app mounted separately from /")
    require(boot_rec.get("etc_tributary_mount", {}).get("mount_point") == "/", "etc/tributary mounted separately from /")

    # Correlate every observed payload file digest inside guest against ext4 & v2!
    obs = boot_rec.get("observed_payload", {})
    require(set(obs) == set(v2_decl), f"guest observed payload paths differ from v2 catalog")
    for rel, vm in v2_decl.items():
        om = obs[rel]
        require(om["kind"] == vm["kind"] and om["mode"] == vm["mode"] and om["uid"] == vm["uid"] and om["gid"] == vm["gid"],
                f"guest observed metadata mismatch on {rel}")
        require(om["dev"] == boot_rec["root_dev"], f"guest observed path {rel} on wrong device {om['dev']}")
        if vm["kind"] == "file":
            require(om["size"] == vm["size"] and om["sha256"] == vm["content_sha256"], f"guest observed digest mismatch on {rel}")
    return img


def _check_live_events(summary, events, pm, down):
    """Join the VM, capture, transfer and guest records instead of trusting case counts."""
    def one(**fields):
        matches = [e for e in events if all(e.get(k) == v for k, v in fields.items())]
        require(len(matches) == 1, f"missing or duplicate event {fields}")
        return matches[0]

    require(down.get("event") == "worker_down" and down["worker"] == "worker-0",
            "stop receipt is for the wrong worker")
    header = one(run_id=summary["run_id"], run_nonce=summary["run_nonce"])
    require(header["runtime_template_sha256"] == summary["runtime_template"]["runtime_template_sha256"],
            "runtime template differs from start record")
    seed = one(point=pm["seed_point_id"], of=one(started="source")["id"])
    require(seed["disks"]["boot"] == pm["seed_boot_disk_id"] == summary["seed_boot_disk_id"],
            "seed disk mismatch")
    writer = one(started="writer", worker="worker-0")
    started = [e["id"] for e in events if "started" in e]
    require(len(started) == len(set(started)), "reused machine ID")
    branch_disks = set()
    for name in ("arithmetic", "unseen", "conflict", "mismatch"):
        for side in ("left", "right"):
            entry = pm["workspaces"][name][side]
            machine = entry["machine_id"]
            worker = entry["worker"]
            pt = entry["point_id"]
            disk = entry["disk_id"]
            require(disk not in branch_disks, "reused branch disk")
            branch_disks.add(disk)
            start = one(started=f"{name}-{side}", id=machine, worker=worker)
            ready = one(workspace=name, side=side, parent=seed["point"], child=machine, worker=worker)
            point = one(point=pt, of=machine)
            require(point["disks"]["data"] == disk, "capture disk mismatch")
            sealed = one(sealed_branch=name, side=side, point=pt, worker=worker,
                         root_sha256=entry["sealed_root_sha256"])
            read = one(received=f"{name}_{side}", digest=sealed["vol_sha256"])
            require(read["from"] == disk and ready["t"] == entry["ready_utc"], "branch binding drift")
            require(seed["t"] <= start["t"] <= ready["t"] <= point["t"] <= sealed["t"]
                    <= read["t"] < down["t"], "branch events out of order")
            if name == "unseen":
                require(pm["workspaces"][name]["unseen_chosen_utc"] < point["t"],
                        "unseen inputs chosen after capture")

    for field in ("published", "pre_boot_verified", "cold_boot_verified"):
        require(sorted(e[field] for e in events if field in e) == sorted(BOOTED_CASES),
                f"wrong set of {field} events")
    require(sorted(e["started"] for e in events if e.get("started", "").startswith("boot-"))
            == sorted("boot-" + cid.replace("_", "-") for cid in BOOTED_CASES),
            "unexpected consumer VM")
    frozen = {e["disk"] for e in events if "published" in e}
    require(len(frozen) == len(BOOTED_CASES), "duplicate frozen candidate")
    clones = set()
    for cid in BOOTED_CASES:
        case = summary["cases"][cid]
        consumer = case["consumer"]
        provider = consumer["provider"]
        boot = consumer["boot_record"]
        machine = provider["machine_id"]
        clone = provider["boot_disk_id"]
        require(clone and clone not in (clones | frozen | branch_disks), "reused boot disk")
        clones.add(clone)
        pub = one(published=cid)
        snapshot = one(point=pub["point"], of=writer["id"])
        require(snapshot["disks"][cid] == pub["disk"], f"{cid}: wrong writer disk")
        read = one(pre_boot_verified=cid, from_disk=pub["disk"], worker="worker-1",
                   sha256=case["assembly"]["image_sha256"])
        start = one(started="boot-" + cid.replace("_", "-"), id=machine, worker="worker-1")
        done = one(cold_boot_verified=cid, machine_id=machine, worker="worker-1",
                   boot_id=boot["boot_id"], log_source="virtax_machine_logs")
        require(snapshot["t"] <= pub["t"] < down["t"] < read["t"] <= provider["started_utc"]
                <= start["t"] <= done["t"], f"{cid}: inconsistent boot chronology")
        require(consumer["log_source"] == done["log_source"] and done["app_ok"] is boot["app_ok"]
                and done["promotion_verdict"] == case["promotion_verdict"]
                and done["result"] == (boot["app_result"]["result"] if boot["app_ok"] else None),
                f"{cid}: boot result event drift")


def _check_live_root(boot, cid):
    require(boot["pid"] == 1 and boot["pid1_comm"] == "box", f"{cid}: missing box PID 1")
    visible = boot["visible_block_devices"]
    require(len(visible) == 1 and visible[0]["bytes"] == IMAGE_SIZE,
            f"{cid}: expected one application disk")
    disk = visible[0]
    devices = [d for d in boot["all_block_devices"] if d["bytes"] > 0 and d["name"] != "pmem0"]
    require(devices == visible, f"{cid}: conflicting block inventories")
    root = boot["root_mount"]
    require(root == boot["srv_app_mount"] == boot["etc_tributary_mount"]
            and root["dev"] == disk["dev"] == boot["root_dev"]
            and root["mount_point"] == root["root"] == "/"
            and root["fstype"] == "ext4" and root["source"] == "/dev/" + disk["name"],
            f"{cid}: root and payload must resolve to the sole application disk")
    roots = []
    for line in boot["root_mountinfo"].splitlines():
        left, right = line.split(" - ", 1)
        fields = left.split()
        path = fields[4]
        if path == "/":
            roots.append((fields[2], fields[3], *right.split()[:2]))
        else:
            require(not any(path == p or path.startswith(p + "/") or p.startswith(path + "/")
                            for p in ("/srv/app", "/etc/tributary", "/box", "/opt/m10")),
                    f"{cid}: mount overlaps application or runtime path")
    require(roots == [(disk["dev"], "/", "ext4", root["source"])], f"{cid}: mountinfo drift")


def verify_run(run_dir: Path, *, require_live_virtax: bool = False) -> dict:
    """Verify a complete M10 local OR live Virtax run directory strictly offline."""
    _assert_no_fuse(Path(__file__).resolve())
    run_dir = Path(run_dir).resolve()
    summary_path = run_dir / "summary.json"
    require(summary_path.is_file(), f"missing {summary_path}")
    summary = json.loads(summary_path.read_text())

    mode = summary.get("execution_mode")
    require(mode in ("local_chroot_smoke_not_vm_boot", "live_virtax_cold_boot"), f"unknown execution_mode: {mode!r}")
    if require_live_virtax:
        require(mode == "live_virtax_cold_boot", f"expected live_virtax_cold_boot, got {mode!r}")
    require(summary.get("gate_passed") is True, "summary reports gate_passed != True")

    ev_dir = run_dir / "evidence"
    require(ev_dir.is_dir(), f"missing evidence dir: {ev_dir}")

    # Verify pinned runtime template
    tmpl_meta = verify_runtime_template(ev_dir / "runtime_template", expected_sha=summary["runtime_template"]["runtime_template_sha256"])

    # Verify exact required case set (reject missing cases!)
    cases = summary.get("cases", {})
    require(set(cases) == set(REQUIRED_CASES), f"case set mismatch: got {sorted(cases)}, want {sorted(REQUIRED_CASES)}")

    # Decompress base 64 MiB ext4 image once
    base_xz = ev_dir / "base_img.xz"
    require(base_xz.is_file(), f"missing {base_xz}")
    base_bytes = lzma.decompress(base_xz.read_bytes())

    # Live Virtax strict provider & event controls (M10.2 & M10.3!)
    events = []
    down_event = None
    seen_boot_ids: set[str] = set()
    seed_boot_disk_id = None
    if mode == "live_virtax_cold_boot":
        ev_log = ev_dir / "events.jsonl"
        require(ev_log.is_file(), "missing live events.jsonl")
        events = [json.loads(l) for l in ev_log.read_text().splitlines() if l.strip()]

        # Credential hygiene check on events & summary
        pat = re.compile(r"BEGIN [A-Z ]*PRIVATE|VIRTAX_API_KEY|Bearer |\bsk-[A-Za-z0-9]{10}|AIza|ghp_", re.I)
        require(not pat.search(ev_log.read_text()), "credential pattern found in events.jsonl")

        receipt = summary.get("writer_stop_receipt", "")
        expected_w0_id = summary.get("writer_worker_instance_id", "")
        require(receipt and expected_w0_id and receipt == f"TERMINATED-{expected_w0_id}",
                f"wrong writer stop receipt: {receipt!r} vs expected TERMINATED-{expected_w0_id}")
        down_matches = [e for e in events if e.get("dead") is True and e.get("receipt") == receipt]
        require(len(down_matches) == 1, "missing or duplicate writer-dead event matching stop receipt")
        down_event = down_matches[0]
        seed_boot_disk_id = summary.get("seed_boot_disk_id")
        require(bool(seed_boot_disk_id), "missing seed_boot_disk_id")

        # Require KVM + guest FUSE verification
        kvm_txt = (ev_dir / "kvm.txt").read_text()
        require(kvm_txt.count("KVM_CREATE_VCPU ok") == 2, "missing nested KVM proof on both workers")
        fuse_probe = json.loads((ev_dir / "fuse_probe.txt").read_text())
        require(fuse_probe.get("ok") is True and fuse_probe.get("has_dev_fuse") is True, "guest FUSE probe failed")

        # Explicit topology & kernel-source attribution (M10.3 #3 & Finish Line)
        topo = summary.get("topology", {})
        for k in ("controller_instance", "publisher_worker", "consumer_worker", "storage_host", "kernel_source"):
            require(bool(topo.get(k)), f"missing topology.{k}")
        require(topo["publisher_worker"] != topo["consumer_worker"], "publisher and consumer must be distinct workers")

        # Verify unambiguous 1-to-1 Virtax point/machine/disk -> sealed-volume mapping (M10.3 #2)
        pm_path = ev_dir / "point_map.json"
        require(pm_path.is_file(), "missing live point_map.json")
        pm = json.loads(pm_path.read_text())
        seed_pt = pm.get("seed_point_id")
        require(bool(seed_pt), "missing seed_point_id in point_map.json")
        seen_points: set[str] = set()
        seen_labels: set[str] = set()
        seen_machines: set[str] = set()
        for ws_name in ("arithmetic", "unseen", "conflict", "mismatch"):
            ws_pm = pm.get("workspaces", {}).get(ws_name)
            require(isinstance(ws_pm, dict), f"missing workspace {ws_name} in point_map.json")
            ws_dir = ev_dir / "workspaces" / ws_name
            ws_manifest = load_manifest(ws_dir)
            require(ws_manifest["points"]["base"] == seed_pt, "manifest seed mismatch")
            for side, exp_worker in (("left", "worker-0"), ("right", "worker-1")):
                rec = ws_pm.get(side)
                require(isinstance(rec, dict), f"missing {ws_name}.{side} in point_map.json")
                require(rec.get("worker") == exp_worker, f"{ws_name}.{side}: wrong worker {rec.get('worker')}")
                require(rec.get("parent_point_id") == seed_pt, f"{ws_name}.{side}: parent point != seed")
                pt_id = rec.get("point_id", "")
                m_id = rec.get("machine_id", "")
                d_id = rec.get("disk_id", "")
                lbl = rec.get("session_label", "")
                require(all(bool(x) for x in (pt_id, m_id, d_id, lbl)), f"{ws_name}.{side}: incomplete Virtax IDs")
                require(pt_id not in seen_points, f"ambiguous duplicate point_id: {pt_id}")
                require(lbl not in seen_labels, f"ambiguous duplicate session_label: {lbl}")
                require(m_id not in seen_machines, f"ambiguous duplicate branch machine_id: {m_id}")
                seen_points.add(pt_id)
                seen_labels.add(lbl)
                seen_machines.add(m_id)
                require(lbl == ws_manifest["points"][side], f"{ws_name}.{side}: session_label != manifest point label")
                s_root, s_tr = _sealed_history(ws_dir, side, ws_manifest)
                require(rec.get("sealed_root_sha256") == s_root, f"{ws_name}.{side}: point_map root mismatch")
                require(rec.get("trace_sha256") == digest(encode(s_tr)), f"{ws_name}.{side}: point_map trace mismatch")
        # Confirm unseen workload values were chosen strictly AFTER both unseen branch VMs were ready!
        un_pm = pm["workspaces"]["unseen"]
        chosen_t = un_pm.get("unseen_chosen_utc", "")
        require(bool(chosen_t) and chosen_t > un_pm["left"]["ready_utc"] and chosen_t > un_pm["right"]["ready_utc"],
                "unseen workload must be chosen strictly after both branch VMs are ready")

        _check_live_events(summary, events, pm, down_event)

    verified_cases = {}
    for cid in REQUIRED_CASES:
        cmeta = cases[cid]
        workspace, _, role = cid.partition("_")
        require(cmeta["workspace"] == workspace and cmeta["role"] == (role or "refused"),
                f"{cid}: case role or workspace mismatch")
        ws_dir = ev_dir / "workspaces" / workspace
        require(ws_dir.is_dir(), f"missing workspace for {cid}: {ws_dir}")

        if cid == "conflict":
            require(cmeta["storage_verdict"] == "refused" and cmeta["promotion_verdict"] == "not_promoted", "conflict must refuse")
            manifest = load_manifest(ws_dir)
            store = ChunkStore(ws_dir / "store", chunk_size=manifest["chunk_size"], sync_chunks=False)
            l_sha, l_tr = _sealed_history(ws_dir, "left", manifest)
            r_sha, r_tr = _sealed_history(ws_dir, "right", manifest)
            require(not (ws_dir / "promoted/promoted.json").exists() and "assembly" not in cmeta
                    and "consumer" not in cmeta, "conflict produced an output")
            report = {}
            try:
                # Never publish an output, even if the merger incorrectly admits this pair.
                merge_roots(store, manifest, l_sha, r_sha, l_tr, r_tr, report,
                            verify_chunks=True, expected_root=manifest["base_root_sha256"])
            except Refusal as exc:
                require(str(exc) == cmeta["reason"] and str(exc).startswith("content_ww:")
                        and report.get("conflicts", {}).get("content_ww"),
                        f"expected the recorded content conflict, got {exc}")
                verified_cases[cid] = {"storage_verdict": "refused", "reason": str(exc)}
            else:
                raise Refusal("conflict unexpectedly accepted on offline replay")
            continue

        asm_meta = cmeta["assembly"]
        delta_p = None if cid == "arithmetic_base" else (ev_dir / f"{cid}.delta.xz")
        raw_img = reconstruct_image(base_bytes, delta_p)

        boot_container = cmeta["consumer"] if mode == "live_virtax_cold_boot" else cmeta["smoke"]
        boot_rec = boot_container["boot_record"]

        for key, expected in (("run_id", summary["run_id"]), ("run_nonce", summary["run_nonce"]),
                              ("case_id", cid)):
            require(asm_meta[key] == boot_rec[key] == expected, f"{cid}: {key} mismatch")
        require(cmeta["storage_verdict"] == ("accepted" if role == "merged" else role + "_verified"),
                f"{cid}: wrong storage verdict")
        if role != "merged":
            require(cmeta["promotion_verdict"] == "control", "control marked promoted")
        # Verify v2 catalog, ext4 image, and guest boot record correlation
        _verify_v2_and_ext4(ws_dir, cmeta["role"], asm_meta, tmpl_meta, raw_img, boot_rec)

        # Independent oracle verification!
        oracle = _compute_oracle(cid, cmeta)
        require(boot_rec["app_ok"] is oracle["app_ok"], f"{cid}: app_ok mismatch ({boot_rec['app_ok']} != {oracle['app_ok']})")
        require(boot_rec["exit_status"] == oracle["exit_status"], f"{cid}: exit_status mismatch")
        if oracle["app_ok"]:
            ar = boot_rec["app_result"]
            require(ar["result"] == oracle["result"], f"{cid}: oracle result mismatch ({ar['result']} != {oracle['result']})")
            require(ar["module"] == oracle["module"], f"{cid}: module mismatch")
            require(ar["config_file"] == oracle["config_file"], f"{cid}: config_file mismatch")
            require(ar["obsolete_absent"] is oracle["obsolete_absent"], f"{cid}: obsolete_absent mismatch")
            if "label" in oracle:
                require(ar["label"] == oracle["label"], f"{cid}: label mismatch")
            if cid in ("arithmetic_merged", "unseen_merged"):
                require(cmeta["promotion_verdict"] == "promoted", f"{cid}: must be promoted")
                pp = ws_dir / "promoted/promoted.json"
                require(pp.is_file(), f"{cid}: missing promoted.json")
                pdata = json.loads(pp.read_text())
                require(pdata["merged_root_sha256"] == asm_meta["v2_root_sha256"], f"{cid}: promoted.json root mismatch")
                require(pdata.get("app_check", {}).get("passed") is True, f"{cid}: promoted.json missing passed=True")
                require(pdata.get("app_check", {}).get("image_sha256") == asm_meta["image_sha256"],
                        f"{cid}: promoted.json missing exact bound image_sha256")
        else:
            require(oracle["error_substring"] in boot_rec["app_error"], f"{cid}: missing expected invariant error")
            require(cmeta["promotion_verdict"] == "quarantined", f"{cid}: mismatch must be quarantined")
            require(not (ws_dir / "promoted/promoted.json").exists(), f"{cid}: mismatch must NOT have promoted.json")

            require(cmeta["single_branch_controls_valid"] == {"left": 12, "right": 0},
                    "missing mismatch controls")
            rejection = json.loads((ws_dir / "quarantine/cand/candidate.json").read_bytes())
            require(rejection["app_check"]["passed"] is False and
                    rejection["merged_root_sha256"] == asm_meta["v2_root_sha256"] and
                    rejection["promotion_verdict"] == "quarantined", "missing app rejection")

        # Strict live Virtax single-disk cold-boot checks (M10.2 Evidence Controls & M10.3 #5-#6!)
        if mode == "live_virtax_cold_boot":
            # Verify raw guest startup log parses identically to summary boot_record!
            raw_log_p = ev_dir / "boot_logs" / f"{cid}.log"
            require(raw_log_p.is_file(), f"{cid}: missing raw boot log {raw_log_p}")
            raw_log = raw_log_p.read_text()
            require(raw_log.count("M10_BOOT_RECORD_BEGIN\n") == raw_log.count("\nM10_BOOT_RECORD_END") == 1,
                    f"{cid}: raw boot log missing record markers")
            bs = raw_log.index("M10_BOOT_RECORD_BEGIN\n") + len("M10_BOOT_RECORD_BEGIN\n")
            be = raw_log.index("\nM10_BOOT_RECORD_END")
            require(json.loads(raw_log[bs:be]) == boot_rec, f"{cid}: raw boot log differs from summary boot_record")

            prov = boot_container["provider"]
            # 1. Must start AFTER worker-0 confirmed dead!
            require(down_event["t"] < prov["started_utc"], f"{cid}: early reader started before writer dead!")
            require(prov["worker"] == "worker-1", f"{cid}: consumer must run on worker-1, got {prov['worker']}")
            # 2. Must NOT boot from seed boot disk or resume from a branch point!
            require(prov["boot_disk_id"] != seed_boot_disk_id and prov["cloned_from_disk_id"] != seed_boot_disk_id,
                    f"{cid}: consumer used seed boot disk instead of assembled candidate!")
            require("resumed_from_point" in prov and prov["resumed_from_point"] is None, f"{cid}: consumer resumed from a point instead of cold boot!")
            # 3. Must have SOLE disk (1 block device only, zero post-start attachments!)
            devs = prov["devices"]
            require(len(devs) == 1 and devs[0]["kind"] == "block" and devs[0]["boot"] is True and devs[0]["disk"] == prov["boot_disk_id"],
                    f"{cid}: unexpected consumer disk list: {devs}")
            require(prov.get("post_start_attachments") == [], f"{cid}: forbidden post-start attachment detected!")
            require(prov["command"] == ["/box"] and prov["args"] == ["selftest"],
                    f"{cid}: startup command/args modified: {prov['command']} {prov['args']}")
            # 4. Must match frozen candidate published on worker-0 BEFORE worker-0 stopped!
            pubs = [e for e in events if e.get("published") == cid and e.get("ready") is True and e.get("worker") == "worker-0"]
            require(len(pubs) == 1 and pubs[0]["t"] < down_event["t"], f"{cid}: missing pre-stop ready publication on worker-0")
            require(pubs[0]["disk"] == prov["cloned_from_disk_id"], f"{cid}: consumer boot clone source != published candidate disk")
            require(pubs[0]["digest"] == asm_meta["image_sha256"], f"{cid}: published digest != reconstructed ext4 image digest")
            require(prov["pre_boot_verified_sha256"] == asm_meta["image_sha256"], f"{cid}: pre-boot readback hash mismatch")
            _check_live_root(boot_rec, cid)
            bid = boot_rec["boot_id"]
            require(bool(bid) and bid not in seen_boot_ids, f"{cid}: missing or duplicate kernel boot ID")
            seen_boot_ids.add(bid)
            if role == "merged":
                app = (pdata if boot_rec["app_ok"] else rejection)["app_check"]
                require(app["boot_id"] == bid and app["machine_id"] == prov["machine_id"]
                        and app["image_sha256"] == asm_meta["image_sha256"],
                        f"{cid}: application verdict belongs to another boot")

        verified_cases[cid] = {
            "role": cmeta["role"],
            "image_sha256": asm_meta["image_sha256"],
            "v2_root_sha256": asm_meta["v2_root_sha256"],
            "app_ok": boot_rec["app_ok"],
            "result": boot_rec["app_result"]["result"] if boot_rec["app_ok"] else None,
            "promotion_verdict": cmeta["promotion_verdict"],
            "boot_id": boot_rec.get("boot_id"),
        }

    # Verify active promoted target remained unseen_merged with exact digests (mismatch did NOT overwrite it!)
    act_p = ev_dir / "active_promoted.json"
    require(act_p.is_file() and summary["active_promoted_case"] == "unseen_merged",
            "missing active promotion record")
    act = json.loads(act_p.read_text())
    u_asm = cases["unseen_merged"]["assembly"]
    require(
        act.get("active_case") == "unseen_merged"
        and act.get("fs_uuid") == u_asm["fs_uuid"]
        and act.get("image_sha256") == u_asm["image_sha256"]
        and act.get("v2_root_sha256") == u_asm["v2_root_sha256"],
        "active promoted target corrupted or mismatched",
    )

    return {
        "verified": True,
        "execution_mode": mode,
        "run_id": summary["run_id"],
        "is_live_vm_boot": mode == "live_virtax_cold_boot",
        "runtime_template_sha256": tmpl_meta["runtime_template_sha256"],
        "cases_verified": len(verified_cases),
        "unique_boot_ids": len(seen_boot_ids) if mode == "live_virtax_cold_boot" else None,
        "cases": verified_cases,
    }


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir")
    ap.add_argument("--require-live", action="store_true")
    args = ap.parse_args(argv)
    print(json.dumps(verify_run(Path(args.run_dir), require_live_virtax=args.require_live), indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

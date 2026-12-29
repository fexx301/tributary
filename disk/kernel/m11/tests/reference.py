"""Independent final-image check for this matrix's accepted operations.

Uses the public v1 codec and the seeded operations, without consulting native
trace contents, guest output bytes or the block combiner. This is an expected
image digest check, not a reconstruction of unsaved branch histories.
"""
import hashlib

from device import Refusal, require
from stable import layout


def serial_edits(catalog, batches):
    changes = {}
    for ops in batches:
        for op in ops:
            name, kind = op["path"], op["op"]
            entry = catalog.files.get(name)
            if name in changes:
                data, mode, uid, gid, gen = changes[name]
            elif entry is not None:
                data, mode, uid, gid, gen = entry.data, entry.mode, entry.uid, entry.gid, entry.generation
            elif kind == "create":
                # open(O_CREAT|O_EXCL), write, then explicit chmod.
                changes[name] = (op["text"].encode(), op["mode"], 0, 0, 3)
                continue
            else:
                raise Refusal(f"reference file missing: {name}")
            if kind == "read":
                continue
            if kind == "write":
                data = op["text"].encode()
                gen += 1  # open with O_TRUNC is separate from writing.
            elif kind == "chmod":
                mode = op["mode"]
            elif kind == "chown":
                uid, gid = op["uid"], op["gid"]
            elif kind == "truncate":
                data = data[:op["size"]].ljust(op["size"], b"\0")
            elif kind == "append":
                data += op["text"].encode()
            elif kind == "pwrite":
                off, value = op["offset"], op["text"].encode()
                data = data[:off].ljust(off, b"\0") + value + data[off+len(value):]
            else:
                raise Refusal(f"unexpected reference operation {kind}")
            changes[name] = data, mode, uid, gid, gen + 1
    return changes


def expected_digest(base, catalog, plan):
    batches = plan["left_ops"], plan["right_ops"]
    edits = serial_edits(catalog, batches)
    require(edits == serial_edits(catalog, reversed(batches)), "reference orders disagree")
    view = memoryview(base)
    cursor = 0
    out = hashlib.sha256()
    for name in sorted(edits, key=layout.slot_for_name):
        slot = layout.slot_for_name(name)
        start = layout.slot_meta_block(slot) * layout.BLOCK_SIZE
        require(start >= cursor, "reference slot collision")
        data, mode, uid, gid, gen = edits[name]
        out.update(view[cursor:start])
        out.update(layout.encode_slot_meta(slot, layout.STATE_ACTIVE, name, mode, uid, gid,
                                           len(data), gen, hashlib.sha256(data).digest()))
        out.update(data.ljust(layout.MAX_PAYLOAD_BYTES, b"\0"))
        cursor = start + layout.BLOCK_SIZE + layout.MAX_PAYLOAD_BYTES
    out.update(view[cursor:])
    return out.hexdigest()


def expected_conflict(plan):
    """Predict the first conflicting block per axis from the operation list."""
    def footprint(ops):
        reads, writes = set(), set()

        def meta(path):
            return layout.slot_meta_block(layout.slot_for_name(path))

        for op in ops:
            kind = op["op"]
            if kind == "listdir":
                reads.update(layout.slot_meta_block(i) for i in range(layout.SLOT_COUNT))
                continue
            if kind == "off_duty":
                reads.add(meta(op["peer"]))
                block = meta(op["target"])
            else:
                block = meta(op["path"])
            reads.add(block)
            if kind not in ("read", "stat", "stat_absent"):
                writes.add(block)
        return reads, writes

    lr, lw = footprint(plan["left_ops"])
    rr, rw = footprint(plan["right_ops"])
    conflicts = [("both_write", lw & rw), ("left_writes_right_reads", lw & rr),
                 ("right_writes_left_reads", rw & lr)]
    return ", ".join(f"{name} at block {min(blocks)}" for name, blocks in conflicts if blocks)


def check_hands(cases):
    accepted = {"two_existing_and_shared_ro", "independent_new_files"}
    refused = {"same_slot_collision", "same_file_identical_edits", "same_file_divergent_edits",
               "two_increments", "delete_versus_edit", "absent_lookup_warm_2ndproc_vs_create",
               "dir_enum_vs_create", "restored_write_vs_read", "clean_remount_after_read",
               "io_error_during_epoch"}
    special = {"cached_write_skew_negative_control", "stale_receipt_and_wrong_parent",
               "v2_dir_link_count_restriction", "app_incompatible_quarantine"}
    require(set(cases) == accepted | refused | special, "wrong hand-case set")
    for name, row in cases.items():
        require(row["passed"] is True, f"{name} failed")
        if name in accepted | refused:
            want = "accepted" if name in accepted else "refused"
            require(row["comparisons"]["candidate"]["verdict"] == want, f"verdict drift: {name}")
    require(cases["stale_receipt_and_wrong_parent"]["wrong_parent_refused"] is True, "parent check")
    require(cases["v2_dir_link_count_restriction"]["mkdir_errno"] == 95, "mkdir restriction")
    q = cases["app_incompatible_quarantine"]
    require(q["storage_verdict"] == "accepted" and q["app_ok"] is False
            and q["promotion_verdict"] == "quarantined"
            and q["previous_good_sha256"] == q["active_after_sha256"], "hand quarantine mismatch")
    c = cases["cached_write_skew_negative_control"]
    warm = c["unsafe_prewarmed_comparisons"]
    io = warm["block_io_below_fs"]
    require(c["supported_mode_refused"] is True and
            c["supported_comparisons"]["candidate"]["verdict"] == "refused"
            and warm["candidate"]["verdict"] == "refused", "write skew admitted")
    require(io["available"] is True and io["naive_would_admit"] is True
            and io["naive_output_sha256"] == warm["image_diff_only"]["output_sha256"],
            "missing lower-layer control")
    for side, name in (("left", "a"), ("right", "b")):
        block = layout.slot_meta_block(layout.slot_for_name(f"app/duty_{name}.txt"))
        require(io[side + "_io_read_ranges"] == [] and io[side + "_io_write_ranges"] == [[block, 2]]
                and c[side + "_cache_page_hits"] > 0, f"missing prewarm evidence: {side}")
    for key, values in (("serial_LR_state", ("0", "1")), ("serial_RL_state", ("1", "0")),
                        ("spliced_impossible_state", ("0", "0"))):
        require((c[key]["duty_a"], c[key]["duty_b"]) == values, "incorrect duty state")


def check_guest_gates(interop, deps):
    for stage in (interop, deps):
        require(stage["gate_passed"] is True and stage["kernel_warnings"] == [], "guest gate failed")
    checks = interop["checks"]
    for mode in ("cached", "uncached"):
        require(checks["ro_interop_" + mode]["passed"] is True and
                checks["rw_roundtrip_" + mode]["native_equals_fuse_remount"] is True and
                checks["rw_roundtrip_" + mode]["passed"] is True, "interop mismatch")
        obs = deps["observations"][mode]
        require(all(obs[k]["passed"] is True for k in
                    ("reads_dcache_eof_2ndproc", "partial_listing_all_1023_meta",
                     "reverted_write_preserved")) and
                obs["partial_listing_all_1023_meta"]["meta_blocks_recorded"] == layout.SLOT_COUNT,
                "dependency observation failed")
    bad = checks["malformed_rejection"]
    require(len(bad) == 9 and all(t["rejected"] is True for t in bad.values()), "interop refusal")
    blocked = deps["disallowed_ops"]
    require(len(blocked) == 16 and all(t["rejected"] is True for t in blocked.values())
            and all(blocked[k]["errno"] == 95 for k in ("flock", "fcntl_lock")), "restrictions drift")
    require(all(deps["seal_crash_checks"][k] is True for k in
                ("fsync_before_crash_left_incomplete", "resume_from_incomplete_refused")), "seal checks")

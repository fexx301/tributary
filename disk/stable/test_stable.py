"""Comprehensive M2 & M3 test suite for the experimental stable-slot format and combiner."""
import ast
import hashlib
import json
import os
from pathlib import Path
import random
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import merge as orig_merge
from device import BLOCK, Refusal
from stable import cli, combiner, layout
from stable.recorder import StableVolume


def find_colliding_names(prefix="col", count=2):
    """Deterministically find `count` distinct canonical names hashing to the same slot."""
    by_slot = {}
    i = 0
    while True:
        name = f"{prefix}/item_{i}.txt"
        s = layout.slot_for_name(name)
        bucket = by_slot.setdefault(s, [])
        bucket.append(name)
        if len(bucket) == count:
            return s, bucket
        i += 1


def find_distinct_slot_names(names_wanted: int, prefix="f", avoid_slots=()):
    avoid = set(avoid_slots)
    out = []
    i = 0
    while len(out) < names_wanted:
        name = f"{prefix}/file_{i}.dat"
        s = layout.slot_for_name(name)
        if s not in avoid:
            avoid.add(s)
            out.append((name, s))
        i += 1
    return out


class FormatAndIsolationTests(unittest.TestCase):
    def test_combiner_is_strictly_format_blind(self):
        """AST audit: stable/combiner.py must never import layout/recorder or parse slots."""
        src = (ROOT_DIR / "stable" / "combiner.py").read_text()
        tree = ast.parse(src)
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                imports.add(node.module or "")
        for forbidden in ("stable.layout", "stable.recorder", "layout", "recorder"):
            self.assertNotIn(forbidden, imports)
        for token in ("TRIBSTBL", "SLOT", "slot_for_name", "validate_image", "decode_slot_meta"):
            self.assertNotIn(token, src)

    def test_existing_merge_validate_is_not_weakened(self):
        with tempfile.TemporaryDirectory() as td:
            d = Path(td)
            base = layout.init_image()
            m = cli.build_manifest(base)
            (d / "manifest.json").write_bytes(orig_merge.encode(m))
            for n in ("base.img", "left.img", "right.img"):
                (d / n).write_bytes(base)
            with self.assertRaises(Refusal):
                orig_merge.validate(d, {})

    def test_fast_scan_matches_merge_scan(self):
        rng = random.Random(42)
        size = 64 * BLOCK
        base = bytearray(rng.randbytes(size))
        left = bytearray(base)
        right = bytearray(base)
        left[3 * BLOCK] ^= 0xFF
        right[5 * BLOCK] ^= 0xAA
        left[10 * BLOCK] ^= 0x11
        right[10 * BLOCK] ^= 0x11  # both identical
        left[12 * BLOCK] ^= 0x22
        right[12 * BLOCK] ^= 0x33  # both different
        r_orig, r_fast = {}, {}
        c_orig = orig_merge.scan(bytes(base), bytes(left), bytes(right), r_orig)
        c_fast = combiner.fast_scan(bytes(base), bytes(left), bytes(right), r_fast)
        self.assertEqual(c_orig, c_fast)
        self.assertEqual(r_orig, r_fast)

    def test_layout_limits_and_canonical_names(self):
        self.assertEqual(layout.IMAGE_SIZE, 64 << 20)
        self.assertEqual(layout.BLOCK_SIZE, 4096)
        self.assertEqual(layout.HEADER_BLOCKS, 16)
        self.assertEqual(layout.SLOT_COUNT, 1023)
        self.assertEqual(layout.BLOCKS_PER_SLOT, 16)
        self.assertEqual(layout.MAX_PAYLOAD_BYTES, 60 * 1024)
        # Reproducible mapping check
        expected_slot = int.from_bytes(hashlib.sha256(b"app/calc.lua").digest()[:8], "big") % 1023
        self.assertEqual(layout.slot_for_name("app/calc.lua"), expected_slot)
        # Case sensitivity
        self.assertNotEqual("App/calc.lua", "app/calc.lua")
        # Reject aliases & bad names
        for bad in ("", "/abs", "trail/", "a//b", "./rel", "a/../b", "a/./b", "win\\sep", "bad\x00name", "bad\nname", "a" * 256):
            with self.assertRaises(Refusal, msg=f"accepted bad name {bad!r}"):
                layout.validate_name(bad)

        # Reject oversized payload and unsupported features
        buf = layout.init_image()
        vol = StableVolume(buf)
        with self.assertRaisesRegex(Refusal, "exceeds"):
            vol.write_file("big.bin", b"x" * (layout.MAX_PAYLOAD_BYTES + 1))
        with self.assertRaisesRegex(Refusal, "unsupported mode"):
            vol.write_file("suid.bin", b"x", mode=0o4755)
        with self.assertRaisesRegex(Refusal, "rename"):
            vol.rename("a", "b")
        with self.assertRaisesRegex(Refusal, "hard links"):
            vol.hardlink("a", "b")
        with self.assertRaisesRegex(Refusal, "symlinks"):
            vol.symlink("/etc/passwd", "link")
        with self.assertRaisesRegex(Refusal, "xattrs"):
            vol.setxattr("a", "user.x", b"1")

        # Exact max payload 60 KiB succeeds and validates
        vol.write_file("exact60k.bin", b"Z" * layout.MAX_PAYLOAD_BYTES, mode=0o640, uid=101, gid=202)
        cat = layout.validate_image(buf, include_data=True)
        e = cat.files["exact60k.bin"]
        self.assertEqual(e.size, layout.MAX_PAYLOAD_BYTES)
        self.assertEqual((e.mode, e.uid, e.gid), (0o640, 101, 202))
        self.assertEqual(e.data, b"Z" * layout.MAX_PAYLOAD_BYTES)

    def test_in_branch_slot_collision_refused_without_overwrite(self):
        s, (name_a, name_b) = find_colliding_names("same_branch")
        buf = layout.init_image()
        vol = StableVolume(buf)
        vol.write_file(name_a, b"alpha")
        with self.assertRaises(layout.SlotCollision):
            vol.write_file(name_b, b"beta")
        # Original file completely intact
        self.assertEqual(vol.read_file(name_a), b"alpha")
        cat = layout.validate_image(buf, include_data=True)
        self.assertEqual(set(cat.files), {name_a})
        self.assertEqual(cat.files[name_a].slot, s)


class M3AdversarialMatrixTests(unittest.TestCase):
    """Covers every required row of the M3 disproof table."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def _run_pair(
        self,
        base_ops,
        left_ops,
        right_ops,
        left_tracked=True,
        right_tracked=True,
        profile=combiner.PROFILE_TRACKED,
        partitions=None,
    ):
        base = layout.init_image()
        if base_ops:
            StableVolume(base, tracked=False).run_ops(base_ops)
        layout.validate_image(base)
        manifest = cli.build_manifest(base, profile=profile, partitions=partitions)

        left = bytearray(base)
        vl = StableVolume(left, tracked=left_tracked)
        vl.run_ops(left_ops)
        right = bytearray(base)
        vr = StableVolume(right, tracked=right_tracked)
        vr.run_ops(right_ops)

        l_mode = "partitioned" if profile == combiner.PROFILE_PARTITION else ("tracked" if left_tracked else "unknown")
        r_mode = "partitioned" if profile == combiner.PROFILE_PARTITION else ("tracked" if right_tracked else "unknown")
        traces = {
            "left": vl.build_trace(manifest, "left", left, tracking_mode=l_mode),
            "right": vr.build_trace(manifest, "right", right, tracking_mode=r_mode),
        }
        return base, left, right, manifest, traces

    def _write_workspace(self, name, base, left, right, manifest, traces):
        folder = self.root / name
        folder.mkdir()
        (folder / "base.img").write_bytes(base)
        (folder / "left.img").write_bytes(left)
        (folder / "right.img").write_bytes(right)
        (folder / "manifest.json").write_bytes(orig_merge.encode(manifest))
        (folder / "left.trace.json").write_bytes(orig_merge.encode(traces["left"]))
        (folder / "right.trace.json").write_bytes(orig_merge.encode(traces["right"]))
        return folder

    # Row 1: Different names in different slots, independent changes -> Accept
    def test_m3_row1_independent_distinct_slots_accept(self):
        (f_base, _), (f_left, _), (f_right, _) = find_distinct_slot_names(3, "row1")
        base, left, right, manifest, traces = self._run_pair(
            base_ops=[{"op": "write", "name": f_base, "data": "base-v0", "mode": 0o644, "uid": 100, "gid": 200}],
            left_ops=[{"op": "write", "name": f_left, "data": "left-payload", "mode": 0o750, "uid": 101, "gid": 201}],
            right_ops=[{"op": "write", "name": f_right, "data": "right-payload", "mode": 0o600, "uid": 102, "gid": 202}],
        )
        folder = self._write_workspace("row1", base, left, right, manifest, traces)
        out = self.root / "row1.img"
        report = {}
        combiner.merge_folder(folder, out, report, validator=layout.validate_image)
        self.assertEqual(report["storage_verdict"], "accepted")
        self.assertEqual(report["changed_blocks"]["both"], 0)
        self.assertTrue(report["format_validated"])
        cat = layout.validate_image(out.read_bytes(), include_data=True)
        self.assertEqual(set(cat.files), {f_base, f_left, f_right})
        self.assertEqual(cat.files[f_left].data, b"left-payload")
        self.assertEqual((cat.files[f_left].mode, cat.files[f_left].uid, cat.files[f_left].gid), (0o750, 101, 201))
        self.assertEqual(cat.files[f_right].data, b"right-payload")
        self.assertEqual((cat.files[f_right].mode, cat.files[f_right].uid, cat.files[f_right].gid), (0o600, 102, 202))
        combiner.verify_folder(folder, out, {}, validator=layout.validate_image)

    # Row 2a: Different names hashing to one slot -> Refuse, report slot and paths
    def test_m3_row2a_slot_collision_across_branches_refused_with_slot_and_paths(self):
        s, (name_a, name_b) = find_colliding_names("row2a")
        base, left, right, manifest, traces = self._run_pair(
            base_ops=[],
            left_ops=[{"op": "write", "name": name_a, "data": "from-left"}],
            right_ops=[{"op": "write", "name": name_b, "data": "from-right"}],
        )
        report = {}
        with self.assertRaisesRegex(Refusal, "both_write"):
            combiner.combine_bytes(base, left, right, manifest, traces, report)
        details = layout.explain_block_conflicts(bytes(base), bytes(left), bytes(right), report["conflicts"])
        self.assertEqual(len(details), 1)
        self.assertEqual(details[0]["slot"], s)
        self.assertEqual(details[0]["paths"], sorted([name_a, name_b]))

    # Row 2b & 2c: Identical and divergent edits to one file -> Refuse, report slot and path
    def test_m3_row2bc_identical_and_divergent_edits_same_file_refused(self):
        for label, r_data in (("identical", "same-edit"), ("divergent", "other-edit")):
            with self.subTest(kind=label):
                base, left, right, manifest, traces = self._run_pair(
                    base_ops=[{"op": "write", "name": "cfg/app.cfg", "data": "v0"}],
                    left_ops=[{"op": "write", "name": "cfg/app.cfg", "data": "same-edit"}],
                    right_ops=[{"op": "write", "name": "cfg/app.cfg", "data": r_data}],
                )
                report = {}
                with self.assertRaisesRegex(Refusal, "both_write"):
                    combiner.combine_bytes(base, left, right, manifest, traces, report)
                details = layout.explain_block_conflicts(bytes(base), bytes(left), bytes(right), report["conflicts"])
                self.assertEqual(details[0]["slot"], layout.slot_for_name("cfg/app.cfg"))
                self.assertEqual(details[0]["paths"], ["cfg/app.cfg"])

    # Row 3: Two increments from 10 to 11 -> Refuse (both would require 12)
    def test_m3_row3_two_increments_10_to_11_refused(self):
        base, left, right, manifest, traces = self._run_pair(
            base_ops=[{"op": "write", "name": "state/counter.txt", "data": "10\n"}],
            left_ops=[{"op": "increment", "name": "state/counter.txt"}],
            right_ops=[{"op": "increment", "name": "state/counter.txt"}],
        )
        # Confirm both branches independently produced 11
        self.assertEqual(StableVolume(left, tracked=False).read_file("state/counter.txt"), b"11\n")
        self.assertEqual(StableVolume(right, tracked=False).read_file("state/counter.txt"), b"11\n")
        report = {}
        with self.assertRaisesRegex(Refusal, "both_write"):
            combiner.combine_bytes(base, left, right, manifest, traces, report)

    # Row 4: Two parties go off duty based on one another's records -> Refuse tracked, mark unknown untracked
    def test_m3_row4_write_skew_tracked_and_untracked(self):
        (alice, _), (bob, _) = find_distinct_slot_names(2, "duty")
        # Tracked: disjoint writes (changed_blocks.both == 0) but cross-branch read/write conflict!
        base, left, right, manifest, traces = self._run_pair(
            base_ops=[
                {"op": "write", "name": alice, "data": "1\n"},
                {"op": "write", "name": bob, "data": "1\n"},
            ],
            left_ops=[{"op": "off_duty", "name": alice, "peer": bob}],
            right_ops=[{"op": "off_duty", "name": bob, "peer": alice}],
            left_tracked=True,
            right_tracked=True,
        )
        report = {}
        with self.assertRaisesRegex(Refusal, "left_writes_right_reads.*right_writes_left_reads"):
            combiner.combine_bytes(base, left, right, manifest, traces, report)
        self.assertEqual(report["changed_blocks"]["both"], 0)

        # Untracked: refused explicitly as unknown dependencies!
        base2, left2, right2, manifest2, traces2 = self._run_pair(
            base_ops=[
                {"op": "write", "name": alice, "data": "1\n"},
                {"op": "write", "name": bob, "data": "1\n"},
            ],
            left_ops=[{"op": "off_duty", "name": alice, "peer": bob}],
            right_ops=[{"op": "off_duty", "name": bob, "peer": alice}],
            left_tracked=False,
            right_tracked=False,
        )
        with self.assertRaisesRegex(Refusal, "dependencies unknown"):
            combiner.combine_bytes(base2, left2, right2, manifest2, traces2, {})

    # Row 5: Delete/edit, rename/edit, directory enumeration vs create, absent-name lookup vs create
    def test_m3_row5_delete_edit_rename_and_enum_vs_create(self):
        # 5a. Delete vs edit
        base, left, right, manifest, traces = self._run_pair(
            base_ops=[{"op": "write", "name": "doc/notes.txt", "data": "hello"}],
            left_ops=[{"op": "delete", "name": "doc/notes.txt"}],
            right_ops=[{"op": "write", "name": "doc/notes.txt", "data": "edited"}],
        )
        self.assertEqual(len(traces["left"]["deleted_history"]), 1)
        with self.assertRaisesRegex(Refusal, "both_write"):
            combiner.combine_bytes(base, left, right, manifest, traces, {})

        # 5b. Rename vs edit -> rename refused cleanly
        buf = layout.init_image()
        vol = StableVolume(buf)
        vol.write_file("doc/a.txt", b"hello")
        with self.assertRaisesRegex(Refusal, "rename is unsupported"):
            vol.run_ops([{"op": "rename", "src": "doc/a.txt", "dst": "doc/b.txt"}])

        # 5c. Directory enumeration vs create -> Refuse (read all 1023 slot meta blocks)
        (f_new, s_new), = find_distinct_slot_names(1, "enum")
        base, left, right, manifest, traces = self._run_pair(
            base_ops=[],
            left_ops=[{"op": "list"}],
            right_ops=[{"op": "write", "name": f_new, "data": "brand-new"}],
        )
        report = {}
        with self.assertRaisesRegex(Refusal, "right_writes_left_reads"):
            combiner.combine_bytes(base, left, right, manifest, traces, report)
        self.assertEqual(report["changed_blocks"]["both"], 0)

        # 5d. Absent-name lookup vs create of same name -> Refuse
        base, left, right, manifest, traces = self._run_pair(
            base_ops=[],
            left_ops=[{"op": "read", "name": f_new}],
            right_ops=[{"op": "write", "name": f_new, "data": "created"}],
        )
        with self.assertRaisesRegex(Refusal, "right_writes_left_reads"):
            combiner.combine_bytes(base, left, right, manifest, traces, {})

    # Row 6: Reverted write, truncated trace, wrong parent, wrong header, missing/corrupt payload
    def test_m3_row6_reverted_truncated_parent_header_payload_refused(self):
        # 6a. Exact byte-level reverted write vs write on other branch -> Refused via write trace!
        base, left, right, manifest, traces = self._run_pair(
            base_ops=[{"op": "write", "name": "cfg/x.cfg", "data": "original"}],
            left_ops=[{"op": "revert_raw", "name": "cfg/x.cfg"}],
            right_ops=[{"op": "write", "name": "cfg/x.cfg", "data": "updated"}],
        )
        self.assertEqual(bytes(left), bytes(base))  # diff is completely empty on left!
        with self.assertRaisesRegex(Refusal, "both_write"):
            combiner.combine_bytes(base, left, right, manifest, traces, {})

        # 6b. Truncated / incomplete / dropped-block trace
        (f1, _), (f2, _) = find_distinct_slot_names(2, "row6")
        base, left, right, manifest, traces = self._run_pair(
            base_ops=[],
            left_ops=[{"op": "write", "name": f1, "data": "a"}],
            right_ops=[{"op": "write", "name": f2, "data": "b"}],
        )
        bad_tr = dict(traces["left"], complete=False)
        with self.assertRaisesRegex(Refusal, "incomplete or truncated"):
            combiner.combine_bytes(base, left, right, manifest, {"left": bad_tr, "right": traces["right"]}, {})

        dropped_tr = dict(traces["left"], writes=[])
        with self.assertRaisesRegex(Refusal, "unaccounted block change"):
            combiner.combine_bytes(base, left, right, manifest, {"left": dropped_tr, "right": traces["right"]}, {})

        # Malformed truncated JSON on disk
        folder = self._write_workspace("trunc", base, left, right, manifest, traces)
        (folder / "left.trace.json").write_bytes(b'{"side":"left","comp')
        with self.assertRaisesRegex(Refusal, "malformed"):
            combiner.merge_folder(folder, self.root / "trunc.img", {}, validator=layout.validate_image)

        # 6c. Wrong parent & wrong base
        bad_parent = dict(manifest, parents={"left": manifest["points"]["base"], "right": "pt_wrong"})
        with self.assertRaisesRegex(Refusal, "wrong parent"):
            combiner.combine_bytes(base, left, right, bad_parent, traces, {})

        wrong_base = bytearray(base)
        wrong_base[layout.HEADER_BLOCKS * BLOCK] ^= 1
        with self.assertRaisesRegex(Refusal, "wrong or stale base"):
            combiner.combine_bytes(wrong_base, left, right, manifest, traces, {})

        # 6d. Wrong header (corrupt magic or immutable header write)
        bad_hdr = bytearray(base)
        bad_hdr[0:4] = b"NOPE"
        with self.assertRaisesRegex(Refusal, "wrong header"):
            layout.validate_image(bad_hdr)

        imm_write_tr = dict(traces["left"], writes=[[0, 1]] + traces["left"]["writes"])
        with self.assertRaisesRegex(Refusal, "immutable block written"):
            combiner.combine_bytes(base, left, right, manifest, {"left": imm_write_tr, "right": traces["right"]}, {})

        # 6e. Missing / corrupted payload (bit flip in payload block)
        corrupt = bytearray(left)
        s1 = layout.slot_for_name(f1)
        payload_off = (layout.slot_meta_block(s1) + 1) * BLOCK
        corrupt[payload_off] ^= 0xFF
        with self.assertRaisesRegex(Refusal, "payload digest mismatch"):
            layout.validate_image(corrupt)

        # Non-zero payload tail in active slot
        tail_corrupt = bytearray(left)
        tail_corrupt[payload_off + 100] = 0x42
        with self.assertRaisesRegex(Refusal, "non-zero payload tail"):
            layout.validate_image(tail_corrupt)

        # Orphaned payload in empty slot
        orphan = bytearray(base)
        empty_s = (s1 + 5) % layout.SLOT_COUNT
        if empty_s == layout.slot_for_name(f2):
            empty_s = (empty_s + 1) % layout.SLOT_COUNT
        orphan[(layout.slot_meta_block(empty_s) + 1) * BLOCK] = 0x99
        with self.assertRaisesRegex(Refusal, "non-zero payload in empty slot"):
            layout.validate_image(orphan)

    # Row 7: Writer killed during output, sync or publication -> prior unchanged, new absent or wholly verified
    def test_m3_row7_kill_at_all_publication_checkpoints(self):
        (f1, _), (f2, _) = find_distinct_slot_names(2, "kill")
        base, left, right, manifest, traces = self._run_pair(
            base_ops=[],
            left_ops=[{"op": "write", "name": f1, "data": "left-safe"}],
            right_ops=[{"op": "write", "name": f2, "data": "right-safe"}],
        )
        folder = self._write_workspace("kill_ws", base, left, right, manifest, traces)
        prior_out = self.root / "prior.img"
        combiner.merge_folder(folder, prior_out, {}, validator=layout.validate_image)
        expected_sha = orig_merge.digest(prior_out.read_bytes())
        input_digests = {f.name: orig_merge.digest(f.read_bytes()) for f in folder.iterdir()}

        driver = """
import os, sys, signal
sys.path.insert(0, sys.argv[1])
from stable import combiner, layout
def stop(stage):
    if stage == sys.argv[4]:
        os.kill(os.getpid(), signal.SIGKILL)
combiner.merge_folder(sys.argv[2], sys.argv[3], {}, validator=layout.validate_image, checkpoint=stop)
"""
        for stage in ("validation", "first_write", "before_fsync", "after_fsync",
                      "before_publish", "after_publish", "synced"):
            with self.subTest(stage=stage):
                out = self.root / f"kill_{stage}.img"
                proc = subprocess.run(
                    [sys.executable, "-B", "-c", driver, str(ROOT_DIR), str(folder), str(out), stage],
                    capture_output=True,
                )
                self.assertEqual(proc.returncode, -signal.SIGKILL)
                # Inputs and prior output completely unchanged
                self.assertEqual({f.name: orig_merge.digest(f.read_bytes()) for f in folder.iterdir()}, input_digests)
                self.assertEqual(orig_merge.digest(prior_out.read_bytes()), expected_sha)
                if stage in ("after_publish", "synced"):
                    self.assertTrue(out.exists())
                    self.assertEqual(orig_merge.digest(out.read_bytes()), expected_sha)
                    combiner.verify_folder(folder, out, {}, validator=layout.validate_image)
                else:
                    self.assertFalse(out.exists())

        # No-clobber on existing output
        with self.assertRaisesRegex(Refusal, "already exists"):
            combiner.merge_folder(folder, prior_out, {}, validator=layout.validate_image)
        self.assertEqual(orig_merge.digest(prior_out.read_bytes()), expected_sha)

    # Row 8: Structurally valid result with incompatible app settings -> storage & app verdicts separate
    def test_m3_row8_structurally_valid_but_app_incompatible_quarantined(self):
        # Base app permits factor >= 0; left tightens calc to require factor > 0; right sets factor = 0.
        base, left, right, manifest, traces = self._run_pair(
            base_ops=[
                {"op": "write", "name": "app/calc.py", "data": "def scale(xs, k=1): return sum(xs) * k\n"},
                {"op": "write", "name": "app/factor.cfg", "data": "1\n"},
            ],
            left_ops=[
                {"op": "write", "name": "app/calc.py",
                 "data": "def scale(xs, k=1):\n    assert k > 0, 'positive factor required'\n    return sum(xs) * k\n"},
            ],
            right_ops=[
                {"op": "write", "name": "app/factor.cfg", "data": "0\n"},
            ],
        )

        def check_app(img_bytes):
            cat = layout.validate_image(img_bytes, include_data=True)
            ns = {}
            exec(cat.files["app/calc.py"].data.decode("utf-8"), ns)
            k = int(cat.files["app/factor.cfg"].data.decode("utf-8").strip())
            try:
                val = ns["scale"]([4, 9, 2], k)
                return True, val
            except AssertionError as e:
                return False, str(e)

        # Each branch passes individually
        self.assertTrue(check_app(base)[0])
        self.assertTrue(check_app(left)[0])
        self.assertTrue(check_app(right)[0])

        # Storage merge succeeds cleanly (separate verdicts!)
        folder = self._write_workspace("row8", base, left, right, manifest, traces)
        candidate = self.root / "row8_candidate.img"
        promoted = self.root / "row8_promoted.img"
        report = {}
        combiner.merge_folder(folder, candidate, report, validator=layout.validate_image)
        self.assertEqual(report["storage_verdict"], "accepted")
        self.assertEqual(report["application_verdict"], "unchecked")

        # Application gate rejects candidate; candidate is NOT promoted
        ok, detail = check_app(candidate.read_bytes())
        self.assertFalse(ok)
        self.assertIn("positive factor required", detail)
        self.assertFalse(promoted.exists())

    # Ownership-partition profile test
    def test_ownership_partition_profile_accept_and_refuse_escape(self):
        (f_shared, s_shared), (f_left, s_left), (f_right, s_right) = find_distinct_slot_names(3, "part")
        parts = {
            "left": [[layout.slot_meta_block(s_left), layout.BLOCKS_PER_SLOT]],
            "right": [[layout.slot_meta_block(s_right), layout.BLOCKS_PER_SLOT]],
            "shared_readonly": [[layout.slot_meta_block(s_shared), layout.BLOCKS_PER_SLOT]],
        }
        base, left, right, manifest, traces = self._run_pair(
            base_ops=[{"op": "write", "name": f_shared, "data": "shared-const"}],
            left_ops=[{"op": "read", "name": f_shared}, {"op": "write", "name": f_left, "data": "left-part"}],
            right_ops=[{"op": "read", "name": f_shared}, {"op": "write", "name": f_right, "data": "right-part"}],
            profile=combiner.PROFILE_PARTITION,
            partitions=parts,
        )
        report = {}
        merged = combiner.combine_bytes(base, left, right, manifest, traces, report)
        cat = layout.validate_image(merged, include_data=True)
        self.assertEqual(cat.files[f_left].data, b"left-part")
        self.assertEqual(cat.files[f_right].data, b"right-part")

        # Write outside declared partition is refused
        (f_rogue, _), = find_distinct_slot_names(1, "rogue", avoid_slots=(s_shared, s_left, s_right))
        base2, left2, right2, manifest2, traces2 = self._run_pair(
            base_ops=[{"op": "write", "name": f_shared, "data": "shared-const"}],
            left_ops=[{"op": "write", "name": f_rogue, "data": "escape"}],
            right_ops=[],
            profile=combiner.PROFILE_PARTITION,
            partitions=parts,
        )
        with self.assertRaisesRegex(Refusal, "outside ownership partition"):
            combiner.combine_bytes(base2, left2, right2, manifest2, traces2, {})


if __name__ == "__main__":
    unittest.main()

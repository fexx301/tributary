"""Offline unit tests for M11 codec, adapter invariants, delta codec, collector, and combiner isolation.

Runs natively on macOS and Linux with zero FUSE, zero kernel module, and zero cloud dependencies.
"""
from __future__ import annotations

import ast
from pathlib import Path
import sys
import unittest

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal
from merge import digest, encode
from stable import cli as v1_cli
from stable import combiner, layout
from stable.recorder import StableVolume
from kernel.m11.tools.codec import (
    BITMAP_BYTES,
    bitmap_to_blocks,
    blocks_to_bitmap,
    build_known_vector_image,
    build_native_receipt,
    decode_block_delta,
    encode_block_delta,
    receipt_to_tracked_trace,
    verify_known_vectors,
)
from kernel.m11.tools.collector import selftest_collector
from kernel.m11.tools.controller import parse_block_trace_lines, run_three_comparisons


class TestM11Offline(unittest.TestCase):
    def test_known_vectors_exact(self):
        vecs = verify_known_vectors()
        by_path = {v["path"]: (v["slot"], v["meta_block"]) for v in vecs}
        self.assertEqual(by_path["srv/app/calc.lua"], (547, 8768))
        self.assertEqual(by_path["etc/tributary/factor.conf"], (98, 1584))
        self.assertEqual(by_path["app/col_16.dat"], (943, 15104))
        self.assertEqual(by_path["app/col_18.dat"], (943, 15104))

        img, meta = build_known_vector_image()
        cat = layout.validate_image(img, include_data=True)
        self.assertEqual(set(cat.files.keys()), {"srv/app/calc.lua", "etc/tributary/factor.conf", "app/col_16.dat"})
        self.assertEqual(meta["files"]["srv/app/calc.lua"]["uid"], 101)
        self.assertEqual(meta["files"]["etc/tributary/factor.conf"]["mode"], 0o640)

    def test_bitmap_roundtrip(self):
        blocks = {0, 1, 15, 16, 98, 1584, 8768, 15104, 16383}
        raw = blocks_to_bitmap(blocks)
        self.assertEqual(len(raw), BITMAP_BYTES)
        self.assertEqual(bitmap_to_blocks(raw), blocks)

    def test_delta_roundtrip(self):
        base = layout.init_image()
        target = bytearray(base)
        vol = StableVolume(target, tracked=False)
        vol.write_file("srv/app/calc.lua", b"return 42\n", mode=0o644, uid=101, gid=201)
        delta = encode_block_delta(base, target)
        self.assertLess(len(delta), 4096)
        reconstructed = decode_block_delta(base, delta)
        self.assertEqual(reconstructed, target)

    def test_combiner_remains_format_blind(self):
        src = (ROOT_DIR / "stable" / "combiner.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    imported.add(a.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module)
        for forbidden in ("stable.layout", "stable.recorder", "kernel.m11", "mounted"):
            self.assertFalse(any(m.startswith(forbidden) for m in imported), f"combiner imported {forbidden}")

    def test_adapter_never_upgrades_coverage_or_strips_prior(self):
        base, _ = build_known_vector_image()
        manifest = v1_cli.build_manifest(base)
        base_sha = digest(base)
        policy = {"declared_dirs": ["", "srv", "srv/app"], "mode": "cached"}

        good_prior = build_native_receipt(
            manifest=manifest,
            side="left",
            epoch_id="ep-1",
            epoch_gen=1,
            image_sha256=base_sha,
            recording_mode="native_cached",
            mount_policy=policy,
            complete=True,
            coverage_valid=True,
            epoch_prewarmed=False,
            frozen=True,
            io_errors=0,
            open_handles_at_freeze=0,
            reads={1584, 8768},
            writes={8768},
        )
        tr_good = receipt_to_tracked_trace(good_prior, manifest, "left", expected_image_sha=base_sha)
        self.assertEqual(tr_good["dependency_tracking"], "tracked")
        self.assertEqual(tr_good["deleted_history"], [])

        # Every unsafe condition MUST degrade to unknown or incomplete (combiner MUST refuse!)
        unsafe_mutations = [
            {"complete": False},
            {"frozen": False},
            {"coverage_valid": False},
            {"epoch_prewarmed": True},
            {"io_errors": 1},
            {"open_handles_at_freeze": 1},
            {"recording_mode": "block_io_only"},
            {"recording_mode": "image_diff_only"},
            {"recording_mode": "fuse_v1_cached_diagnostic"},
        ]
        for mut in unsafe_mutations:
            kwargs = dict(
                manifest=manifest,
                side="left",
                epoch_id="ep-bad",
                epoch_gen=1,
                image_sha256=base_sha,
                recording_mode="native_cached",
                mount_policy=policy,
                complete=True,
                coverage_valid=True,
                epoch_prewarmed=False,
                frozen=True,
                io_errors=0,
                open_handles_at_freeze=0,
                reads={1584},
                writes=set(),
            )
            kwargs.update(mut)
            bad = build_native_receipt(**kwargs)
            tr_bad = receipt_to_tracked_trace(bad, manifest, "left", expected_image_sha=base_sha)
            self.assertTrue(
                tr_bad["dependency_tracking"] != "tracked" or tr_bad["complete"] is not True,
                f"adapter upgraded unsafe mutation {mut}!",
            )

        # Stripping a prior read block MUST raise Refusal!
        stripped = build_native_receipt(
            manifest=manifest,
            side="left",
            epoch_id="ep-2",
            epoch_gen=2,
            image_sha256=base_sha,
            recording_mode="native_cached",
            mount_policy=policy,
            complete=True,
            coverage_valid=True,
            epoch_prewarmed=False,
            frozen=True,
            io_errors=0,
            open_handles_at_freeze=0,
            reads={8768},  # stripped 1584!
            writes={8768},
            prior_receipt_sha256=digest(encode(good_prior)),
        )
        with self.assertRaises(Refusal):
            receipt_to_tracked_trace(stripped, manifest, "left", prior_receipt=good_prior, expected_image_sha=base_sha)

        # Stripping a prior write block MUST raise Refusal!
        stripped_w = build_native_receipt(
            manifest=manifest,
            side="left",
            epoch_id="ep-2",
            epoch_gen=2,
            image_sha256=base_sha,
            recording_mode="native_cached",
            mount_policy=policy,
            complete=True,
            coverage_valid=True,
            epoch_prewarmed=False,
            frozen=True,
            io_errors=0,
            open_handles_at_freeze=0,
            reads={1584, 8768},
            writes=set(),  # stripped 8768!
            prior_receipt_sha256=digest(encode(good_prior)),
        )
        with self.assertRaises(Refusal):
            receipt_to_tracked_trace(stripped_w, manifest, "left", prior_receipt=good_prior, expected_image_sha=base_sha)

    def test_synthetic_omitted_read_write_skew_comparison(self):
        """Verify three-way comparison behavior on write skew when lower layer omits cached reads."""
        base = layout.init_image()
        vb = StableVolume(base, tracked=False)
        vb.write_file("app/a.txt", b"1\n")
        vb.write_file("app/b.txt", b"1\n")
        manifest = v1_cli.build_manifest(base)

        left = bytearray(base)
        vl = StableVolume(left, tracked=True)
        vl.run_ops([{"op": "off_duty", "name": "app/a.txt", "peer": "app/b.txt"}])

        right = bytearray(base)
        vr = StableVolume(right, tracked=True)
        vr.run_ops([{"op": "off_duty", "name": "app/b.txt", "peer": "app/a.txt"}])

        policy = {"declared_dirs": ["", "app"], "mode": "cached"}
        rec_l = build_native_receipt(
            manifest=manifest, side="left", epoch_id="l1", epoch_gen=1,
            image_sha256=digest(left), recording_mode="native_cached", mount_policy=policy,
            complete=True, coverage_valid=True, epoch_prewarmed=False, frozen=True,
            io_errors=0, open_handles_at_freeze=0, reads=vl.reads, writes=vl.writes,
        )
        rec_r = build_native_receipt(
            manifest=manifest, side="right", epoch_id="r1", epoch_gen=1,
            image_sha256=digest(right), recording_mode="native_cached", mount_policy=policy,
            complete=True, coverage_valid=True, epoch_prewarmed=False, frozen=True,
            io_errors=0, open_handles_at_freeze=0, reads=vr.reads, writes=vr.writes,
        )
        # Simulate lower-layer block I/O seeing ONLY writes (reads hit cache!)
        from merge import ranges
        bio_l = {"available": True, "read_ranges": [], "write_ranges": ranges(vl.writes)}
        bio_r = {"available": True, "read_ranges": [], "write_ranges": ranges(vr.writes)}

        res = run_three_comparisons(base, left, right, manifest, rec_l, rec_r, bio_l, bio_r)
        cmp = res["comparisons"]
        # Image diff alone wrongly admits!
        self.assertTrue(cmp["image_diff_only"]["would_admit"])
        # Raw block I/O honest refuses (unknown), naive wrongly admits!
        self.assertEqual(cmp["block_io_below_fs"]["honest_verdict"], "refused")
        self.assertTrue(cmp["block_io_below_fs"]["naive_would_admit"])
        # Candidate with FS-supplied logical bitmaps REFUSES write skew!
        self.assertEqual(cmp["candidate"]["verdict"], "refused")
        self.assertIsNone(res["merged_bytes"])

    def test_tracefs_parser(self):
        sample = (
            "  python3-123 [000] ... 10.0: block_bio_queue: 253,16 R 12672 + 8 [python3]\n"
            "  python3-123 [000] ... 10.1: block_rq_issue: 253,16 WS 8192 (W) 70144 + 16 [python3]\n"
            "  python3-123 [000] ... 10.2: block_bio_queue: 253,0 R 0 + 8 [otherdev]\n"
        )
        parsed = parse_block_trace_lines(sample, 253, 16)
        self.assertEqual(parsed["read_blocks"], {1584})
        self.assertEqual(parsed["write_blocks"], {8768, 8769})
        self.assertEqual(parsed["read_events"], 1)
        self.assertEqual(parsed["write_events"], 1)

    def test_collector_selftest(self):
        res = selftest_collector()
        self.assertTrue(res["collector_selftest_passed"])
        self.assertTrue(res["corrupted_chunk_rejected_and_recovered"])
        self.assertTrue(res["serial_stream_interrupted_and_reordered_ok"])


if __name__ == "__main__":
    unittest.main()

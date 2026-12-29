"""Offline mutation & independence tests for kernel/m11/verify.py (M11.6)."""
from __future__ import annotations

import ast
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT_DIR = Path(__file__).resolve().parents[3]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from device import Refusal
from kernel.m11.verify import verify_live_run


from recording import extract


class TestM11VerifierMutations(unittest.TestCase):
    def test_verify_is_offline_and_fuse_free(self):
        src = (ROOT_DIR / "kernel" / "m11" / "verify.py").read_text(encoding="utf-8")
        tree = ast.parse(src)
        mods = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for a in node.names:
                    mods.add(a.name)
            elif isinstance(node, ast.ImportFrom) and node.module:
                mods.add(node.module)
        for bad in ("pyfuse3", "trio", "subprocess", "fcntl", "urllib", "http", "socket"):
            self.assertFalse(any(m == bad or m.startswith(bad + ".") for m in mods), f"verify.py imported {bad}")

    def _run_with_mutation(self, mutate_fn):
        with tempfile.TemporaryDirectory(prefix="m11-ver-mut-") as td:
            r = extract("m11.tar.xz", Path(td)) / "m11-live-001"
            # Baseline must pass first!
            ok = verify_live_run(r, require_live=True, require_native=True)
            self.assertTrue(ok["verified"])
            mutate_fn(r)
            with self.assertRaises(Refusal):
                verify_live_run(r, require_live=True, require_native=True)

    def test_missing_case_fails(self):
        def mut(r):
            s = json.loads((r / "summary.json").read_text())
            del s["cases"]["missing_trace"]
            (r / "summary.json").write_text(json.dumps(s))
        self._run_with_mutation(mut)

    def test_duplicate_receipt_fails(self):
        def mut(r):
            src = (r / "evidence/workspaces/arithmetic/left.receipt.json").read_bytes()
            (r / "evidence/workspaces/unseen/left.receipt.json").write_bytes(src)
        self._run_with_mutation(mut)

    def test_early_reader_fails(self):
        def mut(r):
            s = json.loads((r / "summary.json").read_text())
            s["cases"]["arithmetic_merged"]["consumer"]["provider"]["started_utc"] = "2026-12-28T16:14:59.000Z"
            (r / "summary.json").write_text(json.dumps(s))
        self._run_with_mutation(mut)

    def test_swapped_disks_fails(self):
        def mut(r):
            s = json.loads((r / "summary.json").read_text())
            a = s["cases"]["arithmetic_left"]["consumer"]["observation"]["raw_device_sha256"]
            b = s["cases"]["arithmetic_right"]["consumer"]["observation"]["raw_device_sha256"]
            s["cases"]["arithmetic_left"]["consumer"]["observation"]["raw_device_sha256"] = b
            s["cases"]["arithmetic_right"]["consumer"]["observation"]["raw_device_sha256"] = a
            (r / "summary.json").write_text(json.dumps(s))
        self._run_with_mutation(mut)

    def test_altered_trace_fails(self):
        def mut(r):
            p = r / "evidence/workspaces/arithmetic/left.receipt.json"
            rec = json.loads(p.read_text())
            rec["reads"] = [[16, 1]]  # disagrees with read_bitmap_sha256!
            p.write_text(json.dumps(rec))
        self._run_with_mutation(mut)

    def test_false_fuse_attribution_fails(self):
        def mut(r):
            s = json.loads((r / "summary.json").read_text())
            s["cases"]["arithmetic_merged"]["consumer"]["observation"]["mountinfo"] = (
                "101 1 0:42 / /mnt/data ro,relatime - fuse.tributary-stable tributary-stable-v1 ro"
            )
            (r / "summary.json").write_text(json.dumps(s))
        self._run_with_mutation(mut)

    def test_unexpected_acceptance_fails(self):
        """Mutate conflict workspace into disjoint edits so combiner succeeds — verifier MUST fail!"""
        def mut(r):
            wdir = r / "evidence/workspaces/conflict"
            shutil.copy2(r / "evidence/workspaces/arithmetic/left.delta.xz", wdir / "left.delta.xz")
            shutil.copy2(r / "evidence/workspaces/arithmetic/right.delta.xz", wdir / "right.delta.xz")
            shutil.copy2(r / "evidence/workspaces/arithmetic/manifest.json", wdir / "manifest.json")
            # Rebuild valid unique receipts matching the copied disjoint deltas
            pm = json.loads((r / "evidence/point_map.json").read_text())
            pm["workspaces"]["conflict"]["left"]["image_sha256"] = pm["workspaces"]["arithmetic"]["left"]["image_sha256"]
            pm["workspaces"]["conflict"]["right"]["image_sha256"] = pm["workspaces"]["arithmetic"]["right"]["image_sha256"]
            (r / "evidence/point_map.json").write_text(json.dumps(pm))
            for side in ("left", "right"):
                rec = json.loads((r / f"evidence/workspaces/arithmetic/{side}.receipt.json").read_text())
                rec["epoch_id"] = f"mut_conflict_{side}"
                (wdir / f"{side}.receipt.json").write_text(json.dumps(rec))
        self._run_with_mutation(mut)

    def test_unrelated_error_on_conflict_fails(self):
        """Mutate conflict receipt to fail with incomplete trace instead of both_write at block 1584 -> MUST fail!"""
        def mut(r):
            p = r / "evidence/workspaces/conflict/left.receipt.json"
            rec = json.loads(p.read_text())
            rec["complete"] = False
            p.write_text(json.dumps(rec))
        self._run_with_mutation(mut)

    def test_wrong_active_promoted_digest_fails(self):
        def mut(r):
            s = json.loads((r / "summary.json").read_text())
            s["active_promoted_sha256"] = s["cases"]["mismatch_merged"]["image_sha256"]
            (r / "summary.json").write_text(json.dumps(s))
        self._run_with_mutation(mut)


if __name__ == "__main__":
    unittest.main()

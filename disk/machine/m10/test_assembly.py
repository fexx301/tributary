#!/usr/bin/env python3
"""Unit tests for M10.1/M10.2 runtime template, ext4 inspection, and v2-to-root assembly."""
import errno
import json
import lzma
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from recording import extract

from device import Refusal
from machine.m10.assemble import (
    DECLARED_SUBTREES,
    _validate_catalog_scope,
    assemble_boot_image,
    verify_runtime_template,
)
from machine.m10.ext4_inspect import Ext4Image, IMAGE_SIZE, sha256_hex
from machine.m10.verify import reconstruct_image
from v2.branch import init_workspace, merge_workspace_quarantine


class TestM10AssemblyAndInspection(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        run = extract("local.tar.xz", Path(tmp.name))
        cls.summary = json.loads((run / "summary.json").read_bytes())
        cls.ev = run / "evidence"
        cls.base_raw = lzma.decompress((cls.ev / "base_img.xz").read_bytes())

    def test_ext4_inspector_verifies_all_six_reconstructed_images(self):
        self.assertEqual(len(self.base_raw), IMAGE_SIZE)
        for cid in (
            "arithmetic_base",
            "arithmetic_left",
            "arithmetic_right",
            "arithmetic_merged",
            "unseen_merged",
            "mismatch_merged",
        ):
            delta = None if cid == "arithmetic_base" else (self.ev / f"{cid}.delta.xz")
            raw = reconstruct_image(self.base_raw, delta)
            asm = self.summary["cases"][cid]["assembly"]
            self.assertEqual(sha256_hex(raw), asm["image_sha256"], cid)
            img = Ext4Image(raw)
            self.assertEqual(img.fs_uuid, asm["fs_uuid"], cid)
            self.assertEqual(img.entries["box"]["sha256"], self.summary["runtime_template"]["box_sha256"])
            self.assertEqual(img.entries["opt/m10/runner.lua"]["sha256"], self.summary["runtime_template"]["runner_sha256"])
            self.assertEqual(img.entries["opt/m10/LUA-LICENSE.txt"]["sha256"], self.summary["runtime_template"]["license_sha256"])
            # Non-root UID/GID preservation proven inside ext4!
            self.assertEqual(img.entries["etc/tributary/factor.conf"]["uid"], 102)
            self.assertEqual(img.entries["etc/tributary/factor.conf"]["gid"], 202)
            self.assertEqual(img.entries["etc/tributary/factor.conf"]["mode"], 0o640)
            # Deleted file stays deleted in unseen_merged, present in arithmetic controls
            if cid == "unseen_merged":
                self.assertNotIn("srv/app/obsolete.txt", img.entries)
            else:
                self.assertIn("srv/app/obsolete.txt", img.entries)

    def test_ext4_inspector_rejects_corrupted_superblock_and_altered_payload(self):
        # Flip superblock magic
        bad_sb = bytearray(self.base_raw)
        bad_sb[1024 + 56] ^= 0xFF
        with self.assertRaises(ValueError):
            Ext4Image(bytes(bad_sb))

        # Flip dirty state bit
        dirty = bytearray(self.base_raw)
        dirty[1024 + 58] &= ~1
        with self.assertRaises(ValueError):
            Ext4Image(bytes(dirty))

        # Altered payload byte changes file digest and raw image digest
        u_raw = reconstruct_image(self.base_raw, self.ev / "unseen_merged.delta.xz")
        img = Ext4Image(u_raw)
        prov_bytes = img.read_file("etc/m10-provenance.json")
        off = u_raw.index(prov_bytes)
        tampered = bytearray(u_raw)
        tampered[off + 5] ^= 0x01
        self.assertNotEqual(sha256_hex(bytes(tampered)), self.summary["cases"]["unseen_merged"]["assembly"]["image_sha256"])
        img2 = Ext4Image(bytes(tampered))
        self.assertNotEqual(img2.entries["etc/m10-provenance.json"]["sha256"], img.entries["etc/m10-provenance.json"]["sha256"])

    def test_runtime_template_tampering_refused(self):
        with tempfile.TemporaryDirectory() as td:
            tcopy = Path(td) / "tmpl"
            shutil.copytree(self.ev / "runtime_template", tcopy)
            # Clean copy passes
            meta = verify_runtime_template(tcopy, expected_sha=self.summary["runtime_template"]["runtime_template_sha256"])
            self.assertEqual(meta["lua_version"], "5.4.8")

            # Tamper runner.lua
            (tcopy / "runner.lua").write_bytes((tcopy / "runner.lua").read_bytes() + b"\n-- tamper\n")
            with self.assertRaises(Refusal):
                verify_runtime_template(tcopy)

        with tempfile.TemporaryDirectory() as td:
            tcopy = Path(td) / "tmpl"
            shutil.copytree(self.ev / "runtime_template", tcopy)
            # Tamper expected template digest
            with self.assertRaises(Refusal):
                verify_runtime_template(tcopy, expected_sha="0" * 64)

    def test_scope_validator_blocks_paths_outside_declared_subtrees(self):
        # Allowed paths
        _validate_catalog_scope({
            ".": {"kind": "dir"},
            "srv": {"kind": "dir"},
            "srv/app": {"kind": "dir"},
            "srv/app/calc.lua": {"kind": "file"},
            "etc": {"kind": "dir"},
            "etc/tributary": {"kind": "dir"},
            "etc/tributary/factor.conf": {"kind": "file"},
        })
        # Forbidden paths outside /srv/app and /etc/tributary
        for bad in ("box", "opt/m10/runner.lua", "etc/passwd", "srv/other.txt", "etc/m10-provenance.json"):
            with self.assertRaises(Refusal, msg=f"should refuse {bad}"):
                _validate_catalog_scope({bad: {"kind": "file"}})

    def test_provenance_negatives_caught_before_mkfs(self):
        """Even on macOS (without mkfs.ext4), provenance/trace/chunk/sibling errors fail strictly BEFORE staging!"""
        ws_src = self.ev / "workspaces" / "arithmetic"
        tmpl = self.ev / "runtime_template"

        # 1. Sibling root substitution in candidate.json
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            shutil.copytree(ws_src, ws)
            qp = ws / "quarantine/cand/candidate.json"
            qd = json.loads(qp.read_text())
            qd["merged_root_sha256"] = qd["left_root_sha256"]
            qp.write_text(json.dumps(qd))
            with self.assertRaises(Refusal):
                assemble_boot_image(ws, tmpl, Path(td) / "out.img", run_id="t", run_nonce="n", case_id="c", role="merged")

        # 2. Lost trace
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            shutil.copytree(ws_src, ws)
            (ws / "left.trace.json").unlink()
            with self.assertRaises(Refusal):
                assemble_boot_image(ws, tmpl, Path(td) / "out.img", run_id="t", run_nonce="n", case_id="c", role="merged")

        # 3. Missing/incomplete session receipt
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            shutil.copytree(ws_src, ws)
            sp = ws / "right.session.json"
            sd = json.loads(sp.read_text())
            sd["complete"] = False
            sp.write_text(json.dumps(sd))
            with self.assertRaises(Refusal):
                assemble_boot_image(ws, tmpl, Path(td) / "out.img", run_id="t", run_nonce="n", case_id="c", role="merged")

        # 4. Corrupt chunk bytes
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            shutil.copytree(ws_src, ws)
            chunks = sorted(p for p in (ws / "store/chunks").rglob("*") if p.is_file())
            chunks[0].write_bytes(b"TAMPERED")
            with self.assertRaises(Refusal):
                assemble_boot_image(ws, tmpl, Path(td) / "out.img", run_id="t", run_nonce="n", case_id="c", role="merged")

        # 5. Stale quarantine record after receipt changed
        with tempfile.TemporaryDirectory() as td:
            ws = Path(td) / "ws"
            shutil.copytree(ws_src, ws)
            qp = ws / "quarantine/cand/candidate.json"
            qd = json.loads(qp.read_text())
            qd["input_traces"]["left"] = "f" * 64
            qp.write_text(json.dumps(qd))
            with self.assertRaises(Refusal):
                assemble_boot_image(ws, tmpl, Path(td) / "out.img", run_id="t", run_nonce="n", case_id="c", role="merged")

    def test_local_gate_provenance_negatives_all_passed(self):
        negs = self.summary["negatives"]
        for k in ("neg_sibling_root", "neg_lost_trace", "neg_corrupt_chunk", "neg_altered_candidate", "neg_interrupted_pub"):
            self.assertTrue(negs[k]["refused"], f"{k} not refused")


if __name__ == "__main__":
    unittest.main()

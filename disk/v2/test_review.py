"""Regression tests for the independent review of M5–M9."""
import json
from pathlib import Path
import tempfile
import unittest

from device import Refusal
from machine.provenance import audit_mounts, build_boot_manifest, verify_boot_preflight
from v2.branch import (
    REQUIRED_MOUNT_POLICY, init_workspace, merge_workspace_quarantine,
    prepare_branch_session, promote_quarantine, seal_branch_session,
)


class BranchHistory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ws = Path(tmp.name)
        self.manifest = init_workspace(self.ws)["manifest"]
        self.policy = dict(REQUIRED_MOUNT_POLICY)

    def start(self, side="left"):
        return prepare_branch_session(self.ws, side, self.policy)

    def finish(self, volume):
        return seal_branch_session(self.ws, volume.side, volume, self.policy)

    def candidate(self):
        for side in ("left", "right"):
            v = self.start(side)
            v.write_file(side, side.encode())
            self.finish(v)
        return merge_workspace_quarantine(self.ws)

    def test_remount(self):
        v = self.start()
        self.assertIsNone(v.read_file("x"))
        v.write_file("old", b"one")
        self.finish(v)
        v = self.start()
        self.assertEqual(v.read_file("old"), b"one")
        v.write_file("new", b"two")
        self.finish(v)
        v = self.start("right")
        v.write_file("x", b"conflict")
        self.finish(v)
        with self.assertRaisesRegex(Refusal, "name_right_w_left_r"):
            merge_workspace_quarantine(self.ws)

    def test_receipt_binds_reads(self):
        self.candidate()
        path = self.ws / "left.trace.json"
        t = json.loads(path.read_bytes())
        t["reads_name"] = []
        path.write_text(json.dumps(t))
        with self.assertRaisesRegex(Refusal, "receipt mismatch"):
            merge_workspace_quarantine(self.ws)
        with self.assertRaises(Refusal):
            self.start()

    def test_missing_receipt(self):
        self.candidate()
        (self.ws / "right.session.json").unlink()
        with self.assertRaisesRegex(Refusal, "missing session"):
            merge_workspace_quarantine(self.ws)

    def test_earlier_mount_cannot_be_upgraded(self):
        v = prepare_branch_session(self.ws, "left", self.policy, {"has_external_effects": True})
        with self.assertRaisesRegex(Refusal, "context changed"):
            self.finish(v)
        with self.assertRaisesRegex(Refusal, "incomplete"):
            self.start()

    def test_legacy_session_requires_replay(self):
        q = self.candidate()
        path = self.ws / "left.session.json"
        data = json.loads(path.read_bytes())
        data.pop("history_version")
        path.write_text(json.dumps(data))
        with self.assertRaisesRegex(Refusal, "legacy"):
            self.start()
        with self.assertRaisesRegex(Refusal, "legacy"):
            promote_quarantine(self.ws, "candidate", q["merged_root_sha256"], {"passed": True})

    def test_non_boolean_passed(self):
        sha = self.candidate()["merged_root_sha256"]
        result = promote_quarantine(self.ws, "candidate", sha, {"passed": "false"})
        self.assertEqual(result["promotion_verdict"], "quarantined")
        self.assertFalse((self.ws / "promoted/promoted.json").exists())

    def test_stale_read_only_candidate(self):
        sha = self.candidate()["merged_root_sha256"]
        v = self.start()
        self.assertIsNone(v.read_file("right"))
        self.finish(v)
        with self.assertRaisesRegex(Refusal, "stale candidate"):
            promote_quarantine(self.ws, "candidate", sha, {"passed": True})

    def test_wrong_candidate_with_same_parent(self):
        q = self.candidate()
        bm = build_boot_manifest(case_id="review", system_root_id="sys",
            system_root_sha256="a"*64, system_root_desc="read-only",
            workspace_manifest=self.manifest, merged_root_sha256=q["merged_root_sha256"],
            left_root_sha256=q["left_root_sha256"], right_root_sha256=q["right_root_sha256"],
            left_trace_sha256=q["input_traces"]["left"], right_trace_sha256=q["input_traces"]["right"],
            disk_ids={"base":"b","left":"l","right":"r"})
        args = dict(system_root_path=None, store_dir=self.ws / "store")
        self.assertTrue(verify_boot_preflight(bm, **args)["preflight_passed"])
        with self.assertRaises(Refusal):
            verify_boot_preflight(bm, expected_system_root_sha="b"*64, **args)
        bm["persistent_volume"]["merged_root_sha256"] = q["left_root_sha256"]
        with self.assertRaisesRegex(Refusal, "differs"):
            verify_boot_preflight(bm, **args)

    def test_writable_mount_outside_scope(self):
        sample = "1 0 1:0 / / ro - ext4 root ro\n2 1 2:0 / /dev/data rw - ext4 data rw"
        result = audit_mounts(sample, declared_paths=(), disposable_paths=())
        self.assertFalse(result["audit_passed"])
        self.assertEqual(result["escaped_writable_paths"][0]["mount_point"], "/dev/data")

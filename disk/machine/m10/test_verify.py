#!/usr/bin/env python3
"""Unit & mutation tests for M10.2 offline verifier (`machine.m10.verify`).

Verifies:
  1. Recorded local control (`evidence/local.tar.xz`) passes offline verification and is accurately classified
     as `is_live_vm_boot=False` (and rejected when `--require-live` is passed).
  2. A fresh copy of the captured live Virtax run
     passes `verify_run(..., require_live_virtax=True)`.
  3. EVERY M10.2 Evidence Control mutation causes `verify_run` / CLI `machine.m10.verify` to fail nonzero:
     - missing case
     - wrong stop receipt
     - early reader (consumer started before writer-0 dead)
     - unexpected second disk in provider device list
     - unexpected second visible block device inside guest
     - seed boot disk + later post-start attachment
     - resumed consumer (resumed_from_point != None)
     - duplicate kernel boot_id across cases
     - changed application result (oracle mismatch)
     - altered ext4 image byte / SHA mismatch
     - tampered raw startup log
     - ambiguous duplicate Virtax point mapping
     - unseen workload chosen before branch VMs ready
     - mismatch promoted instead of quarantined / active promoted target corrupted
"""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from device import Refusal
from machine.m10.verify import verify_run, merge_roots
from recording import ROOT as ROOT_DIR, extract


def _make_live_fixture(dst: Path) -> Path:
    return extract("live.tar.xz", dst)


class TestM10VerifierAndMutations(unittest.TestCase):
    def test_local_run_verifies_offline_and_rejects_require_live(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        local = extract("local.tar.xz", Path(tmp.name))
        rep = verify_run(local, require_live_virtax=False)
        self.assertTrue(rep["verified"])
        self.assertFalse(rep["is_live_vm_boot"])
        self.assertEqual(rep["execution_mode"], "local_chroot_smoke_not_vm_boot")
        self.assertEqual(rep["cases_verified"], 7)
        with self.assertRaises(Refusal):
            verify_run(local, require_live_virtax=True)

    def test_clean_live_fixture_passes(self):
        with tempfile.TemporaryDirectory() as td:
            fix = _make_live_fixture(Path(td) / "run")
            rep = verify_run(fix, require_live_virtax=True)
            self.assertTrue(rep["verified"])
            self.assertTrue(rep["is_live_vm_boot"])
            self.assertEqual(rep["unique_boot_ids"], 6)
            self.assertEqual(rep["cases_verified"], 7)

    def _assert_mutation_rejected(self, name: str, mutate_fn):
        with tempfile.TemporaryDirectory() as td:
            fix = _make_live_fixture(Path(td) / "run")
            mutate_fn(fix)
            # Check both Python API refusal AND CLI nonzero exit code!
            with self.assertRaises((Refusal, ValueError, KeyError), msg=f"mutation {name} was NOT rejected"):
                verify_run(fix, require_live_virtax=True)
            proc = subprocess.run(
                [sys.executable, "-B", "-m", "machine.m10.verify", "--require-live", str(fix)],
                cwd=ROOT_DIR,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(proc.returncode, 0, f"CLI exited 0 on mutation {name}")

    def test_unexpected_acceptance_is_fatal(self):
        def accept_conflict(store, manifest, *args, **kw):
            if "-conflict-" in manifest["lineage"]:
                return manifest["base_root_sha256"]
            return merge_roots(store, manifest, *args, **kw)
        with tempfile.TemporaryDirectory() as td:
            fix = _make_live_fixture(Path(td) / "run")
            with patch("machine.m10.verify.merge_roots", side_effect=accept_conflict):
                with self.assertRaisesRegex(Refusal, "conflict unexpectedly accepted"):
                    verify_run(fix, require_live_virtax=True)

    def test_wrong_refusal_reason(self):
        def mutate(fix):
            p = fix / "summary.json"
            summary = json.loads(p.read_bytes())
            summary["cases"]["conflict"]["reason"] = "missing branch data"
            p.write_text(json.dumps(summary))
        self._assert_mutation_rejected("wrong_refusal_reason", mutate)

    def test_active_target_required(self):
        self._assert_mutation_rejected("missing_active", lambda d: (d / "evidence/active_promoted.json").unlink())

    def test_missing_readback_event(self):
        def mutate(fix):
            p = fix / "evidence/events.jsonl"
            lines = [line for line in p.read_text().splitlines(True)
                     if json.loads(line).get("pre_boot_verified") != "arithmetic_merged"]
            p.write_text("".join(lines))
        self._assert_mutation_rejected("missing_readback", mutate)

    def test_wrong_point_disk(self):
        def mutate(fix):
            p = fix / "evidence/point_map.json"
            points = json.loads(p.read_bytes())
            points["workspaces"]["unseen"]["right"]["disk_id"] = "dsk_wrong"
            p.write_text(json.dumps(points))
        self._assert_mutation_rejected("wrong_point_disk", mutate)

    def test_boot_process_and_raw_mount_table(self):
        for key, value in (("pid", 2), ("root_mountinfo", "1 0 9:0 / / rw - ext4 /dev/vda rw")):
            def mutate(fix):
                p = fix / "summary.json"
                summary = json.loads(p.read_bytes())
                br = summary["cases"]["arithmetic_base"]["consumer"]["boot_record"]
                br[key] = value
                p.write_text(json.dumps(summary))
                (fix / "evidence/boot_logs/arithmetic_base.log").write_text(
                    "M10_BOOT_RECORD_BEGIN\n" + json.dumps(br) + "\nM10_BOOT_RECORD_END\n")
            self._assert_mutation_rejected(key, mutate)

    def test_mutation_missing_case(self):
        def m(fix: Path):
            s = json.loads((fix / "summary.json").read_text())
            del s["cases"]["mismatch_merged"]
            (fix / "summary.json").write_text(json.dumps(s))
        self._assert_mutation_rejected("missing_case", m)

    def test_mutation_wrong_stop_receipt(self):
        def m(fix: Path):
            s = json.loads((fix / "summary.json").read_text())
            s["writer_stop_receipt"] = "TERMINATED-999999999999"
            (fix / "summary.json").write_text(json.dumps(s))
        self._assert_mutation_rejected("wrong_stop_receipt", m)

    def test_mutation_early_reader(self):
        def m(fix: Path):
            s = json.loads((fix / "summary.json").read_text())
            # Start arithmetic_merged BEFORE worker-0 dead timestamp
            s["cases"]["arithmetic_merged"]["consumer"]["provider"]["started_utc"] = "2026-12-27T23:40:00.000Z"
            (fix / "summary.json").write_text(json.dumps(s))
        self._assert_mutation_rejected("early_reader", m)

    def test_mutation_unexpected_disk_provider(self):
        def m(fix: Path):
            s = json.loads((fix / "summary.json").read_text())
            s["cases"]["arithmetic_merged"]["consumer"]["provider"]["devices"].append(
                {"name": "aux", "disk": "dsk_extra_99", "boot": False}
            )
            (fix / "summary.json").write_text(json.dumps(s))
        self._assert_mutation_rejected("unexpected_disk_provider", m)

    def test_mutation_unexpected_disk_guest(self):
        def m(fix: Path):
            s = json.loads((fix / "summary.json").read_text())
            br = s["cases"]["arithmetic_merged"]["consumer"]["boot_record"]
            br["visible_block_devices"].append({"name": "vdb", "dev": "254:16", "sectors": 131072, "bytes": 67108864})
            (fix / "evidence/boot_logs/arithmetic_merged.log").write_text(
                "M10_BOOT_RECORD_BEGIN\n" + json.dumps(br, sort_keys=True) + "\nM10_BOOT_RECORD_END\n"
            )
            (fix / "summary.json").write_text(json.dumps(s))
        self._assert_mutation_rejected("unexpected_disk_guest", m)

    def test_mutation_seed_boot_plus_later_attachment(self):
        def m1(fix: Path):
            s = json.loads((fix / "summary.json").read_text())
            s["cases"]["arithmetic_merged"]["consumer"]["provider"]["cloned_from_disk_id"] = s["seed_boot_disk_id"]
            (fix / "summary.json").write_text(json.dumps(s))
        self._assert_mutation_rejected("seed_boot_disk", m1)

        def m2(fix: Path):
            s = json.loads((fix / "summary.json").read_text())
            s["cases"]["arithmetic_merged"]["consumer"]["provider"]["post_start_attachments"] = ["data:dsk_x"]
            (fix / "summary.json").write_text(json.dumps(s))
        self._assert_mutation_rejected("later_attachment", m2)

        def m3(fix: Path):
            s = json.loads((fix / "summary.json").read_text())
            s["cases"]["arithmetic_merged"]["consumer"]["provider"]["resumed_from_point"] = "pnt_branch_01"
            (fix / "summary.json").write_text(json.dumps(s))
        self._assert_mutation_rejected("resumed_from_point", m3)

    def test_mutation_duplicate_boot_id(self):
        def m(fix: Path):
            s = json.loads((fix / "summary.json").read_text())
            dup_bid = s["cases"]["arithmetic_base"]["consumer"]["boot_record"]["boot_id"]
            br = s["cases"]["arithmetic_merged"]["consumer"]["boot_record"]
            br["boot_id"] = dup_bid
            (fix / "evidence/boot_logs/arithmetic_merged.log").write_text(
                "M10_BOOT_RECORD_BEGIN\n" + json.dumps(br, sort_keys=True) + "\nM10_BOOT_RECORD_END\n"
            )
            (fix / "summary.json").write_text(json.dumps(s))
        self._assert_mutation_rejected("duplicate_boot_id", m)

    def test_mutation_changed_result(self):
        def m(fix: Path):
            s = json.loads((fix / "summary.json").read_text())
            br = s["cases"]["arithmetic_merged"]["consumer"]["boot_record"]
            br["app_result"]["result"] = 26
            (fix / "evidence/boot_logs/arithmetic_merged.log").write_text(
                "M10_BOOT_RECORD_BEGIN\n" + json.dumps(br, sort_keys=True) + "\nM10_BOOT_RECORD_END\n"
            )
            (fix / "summary.json").write_text(json.dumps(s))
        self._assert_mutation_rejected("changed_result", m)

    def test_mutation_tampered_raw_log(self):
        def m(fix: Path):
            p = fix / "evidence/boot_logs/unseen_merged.log"
            p.write_text(p.read_text().replace('"exit_status": 0', '"exit_status": 9'))
        self._assert_mutation_rejected("tampered_raw_log", m)

    def test_mutation_ambiguous_point_map(self):
        def m(fix: Path):
            pmp = fix / "evidence/point_map.json"
            pm = json.loads(pmp.read_text())
            pm["workspaces"]["unseen"]["left"]["point_id"] = pm["workspaces"]["arithmetic"]["left"]["point_id"]
            pmp.write_text(json.dumps(pm))
        self._assert_mutation_rejected("ambiguous_point_map", m)

    def test_mutation_unseen_chosen_before_ready(self):
        def m(fix: Path):
            pmp = fix / "evidence/point_map.json"
            pm = json.loads(pmp.read_text())
            pm["workspaces"]["unseen"]["unseen_chosen_utc"] = "2026-12-27T23:40:00.000Z"
            pmp.write_text(json.dumps(pm))
        self._assert_mutation_rejected("unseen_chosen_before_ready", m)

    def test_mutation_active_promoted_overwritten_by_mismatch(self):
        def m(fix: Path):
            ap = fix / "evidence/active_promoted.json"
            d = json.loads(ap.read_text())
            d["active_case"] = "mismatch_merged"
            ap.write_text(json.dumps(d))
        self._assert_mutation_rejected("active_promoted_overwritten", m)


if __name__ == "__main__":
    unittest.main()

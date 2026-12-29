"""Independent regression cases from the 27 December handoff review."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from device import Refusal
from stable import cli, layout, combiner
from stable.recorder import StableVolume


class RecorderAudit(unittest.TestCase):
    def test_explicit_override_cannot_upgrade_unknown(self):
        data = layout.init_image()
        m = cli.build_manifest(data)
        volume = StableVolume(data, tracked=False)
        volume.read_file("a")
        for mode in ("tracked", "partitioned"):
            with self.assertRaises(Refusal):
                volume.build_trace(m, "left", data, tracking_mode=mode)

    def test_invalid_owner_does_not_mutate(self):
        data = layout.init_image()
        volume = StableVolume(data)
        volume.write_file("a", b"original")
        with self.assertRaises(Refusal):
            volume.write_file("a", b"changed", uid=-1)
        self.assertEqual(volume.read_file("a"), b"original")
        layout.validate_image(data)

    def test_directory_import_refuses_extended_attributes(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "file"
            p.write_bytes(b"text")
            if hasattr(os, "setxattr"):
                os.setxattr(p, "user.test", b"x")
            else:
                subprocess.run(["xattr", "-w", "user.test", "x", p], check=True)
            with self.assertRaisesRegex(Refusal, "xattrs"):
                StableVolume(layout.init_image()).import_dir(Path(t))

    def test_enumeration_and_reuse(self):
        data = layout.init_image()
        volume = StableVolume(data)
        volume.list_files("empty/")
        self.assertEqual(volume.reads, set(range(16,16384,16)))
        a, b = "app/col_16.dat", "app/col_18.dat"
        self.assertEqual(layout.slot_for_name(a), layout.slot_for_name(b))
        volume.write_file(a, b"x"*4100)
        volume.delete_file(a)
        volume.write_file(b, b"y")
        self.assertEqual(volume.deleted_history[-1]["reused_from"], a)
        self.assertEqual(volume.read_file(b), b"y")
        layout.validate_image(data)


class CLIHistory(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.ws = self.root / "ws"
        self.out = self.root / "output"
        self.trace = self.ws / "left.trace.json"
        self.call("init", self.root / "base")
        self.call("fork", self.root / "base", self.ws)

    def call(self, *args, rc=0):
        log=io.StringIO()
        with redirect_stdout(log):
            code=cli.main([str(a) for a in args])
        self.assertEqual(code,rc,log.getvalue())
        return json.loads(log.getvalue())

    def apply(self, side, ops, *args, rc=0):
        f=self.root / "ops"
        f.write_text(json.dumps(ops))
        return self.call("apply", self.ws, side, f, *args, rc=rc)

    def test_untracked_read_cannot_be_erased(self):
        self.apply("left",[{"op":"read","name":"x"}],"--untracked")
        self.apply("left",[{"op":"write","name":"y","data":"1"}],rc=2)
        self.apply("right",[{"op":"write","name":"x","data":"1"}])
        self.call("merge",self.ws,self.out,rc=2)
        self.assertFalse(self.out.exists())

    def test_previous_read_survives_repeated_apply(self):
        self.apply("left",[{"op":"read","name":"x"}])
        self.apply("left",[{"op":"write","name":"y","data":"1"}])
        self.apply("right",[{"op":"write","name":"x","data":"1"}])
        r=self.call("merge",self.ws,self.out,rc=2)
        self.assertIn("right_writes_left_reads",r["reason"])

    def test_apply_rejects_stale_or_truncated_evidence(self):
        trace=json.loads(self.trace.read_bytes())
        for mutation in ({"complete":False},{"side":"right"},{"image_sha256":"0"*64},
                         {"manifest_sha256":"0"*64},{"reads":[[1,-1]]}):
            before=json.dumps(dict(trace,**mutation))
            self.trace.write_text(before)
            self.apply("left",[],rc=2)
            self.assertEqual(self.trace.read_text(),before)

    def test_invalid_batch_cannot_silently_drop_metadata(self):
        before = self.trace.read_bytes()
        write = {"op": "write", "name": "a", "data": "text"}
        for bad in (dict(write, xattrs={"tag": "value"}), {"op": "read"},
                    {"op": "increment", "name": "a", "delta": 1.5}):
            self.apply("left", [write, bad], rc=2)
            self.assertEqual(self.trace.read_bytes(), before)

    def test_interrupted_read_only_apply_cannot_merge(self):
        original=cli._install
        calls=0
        def crash(path,data):
            nonlocal calls
            calls+=1
            if calls==3:
                raise OSError("simulated interruption before resealing")
            original(path,data)
        with patch.object(cli,"_install",crash):
            self.apply("left",[{"op":"read","name":"absent"}],rc=2)
        self.assertFalse(json.loads(self.trace.read_bytes())["complete"])
        self.call("merge",self.ws,self.out,rc=2)
        self.assertFalse(self.out.exists())

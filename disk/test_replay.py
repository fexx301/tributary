"""The public command must verify the checkout as well as the saved run."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from device import Refusal
import recording


class CaptureTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run = recording.extract("live.tar.xz", Path(tmp.name))

    def test_visible_log_matches_guest(self):
        recording.check_capture(self.run)
        path = self.run / "evidence/boot_logs/arithmetic_merged.log"
        path.write_bytes(path.read_bytes() + b"extra line\n")
        with self.assertRaisesRegex(Refusal, "boot log"):
            recording.check_capture(self.run)

    def test_source_drift(self):
        original = Path.read_bytes

        def changed(path):
            data = original(path)
            return data + b"# changed\n" if path == recording.ROOT / "v2/merger.py" else data

        with patch.object(Path, "read_bytes", changed):
            with self.assertRaisesRegex(Refusal, "v2/merger.py"):
                recording.check_capture(self.run)

    def test_receipt_checksum(self):
        (self.run / "SHA256SUMS").write_bytes((recording.EVIDENCE / "SHA256SUMS").read_bytes())
        (self.run / "receipt").write_text("TERMINATED-wrong")
        with patch.object(recording, "EVIDENCE", self.run):
            with self.assertRaisesRegex(Refusal, "checksum"):
                recording.checked("receipt")

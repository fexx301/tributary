"""Inputs captured on the two virtax workers and in the local control run."""
import io
import json
from pathlib import Path
import tarfile

from device import require
from merge import digest

ROOT = Path(__file__).resolve().parent
EVIDENCE = ROOT / "evidence"
CAPTURE = ("guest.py", "live.mjs", "stage_merge_assemble.py")


def checked(name):
    sums = (EVIDENCE / "SHA256SUMS").read_text().splitlines()
    expected = [sha for sha, path in (line.split() for line in sums) if path == name]
    data = (EVIDENCE / name).read_bytes()
    require(expected == [digest(data)], f"Missing or incorrect checksum for {name}")
    return data


def extract(name, dest):
    """Extract only the recorded regular files and directories, never execute them."""
    with tarfile.open(fileobj=io.BytesIO(checked(name)), mode="r:xz") as archive:
        require(all(m.isfile() or m.isdir() for m in archive), "Unexpected archive member")
        archive.extractall(dest, filter="data")
    return dest


def check_capture(run):
    summary = json.loads((run / "summary.json").read_bytes())
    worker = checked("tdisk-m10boot-w0.created").decode().split()[0]
    receipt = checked("receipt").decode().strip()
    require(worker == summary["writer_worker_instance_id"], "Wrong writer instance")
    require(receipt == summary["writer_stop_receipt"] == "TERMINATED-" + worker,
            "Writer stop receipt disagrees with the recorded instance")
    log = run / "evidence/boot_logs/arithmetic_merged.log"
    require(checked(log.name) == log.read_bytes(), "Checked-in boot log differs from the capture")

    # The three disposable-cluster drivers are fenced for reading, never imported.
    sources = summary["source_digests"]
    require(len(sources) == 15 and set(CAPTURE) <= sources.keys(), "Incomplete source inventory")
    for name, expected in sources.items():
        if name in CAPTURE:
            doc = (ROOT / "capture" / (name + ".md")).read_bytes()
            _, block, _ = doc.split(b"````")
            data = block.split(b"\n", 1)[1]
        else:
            path = (ROOT / name).resolve()
            require(path.is_relative_to(ROOT), "Unexpected path in source inventory")
            data = path.read_bytes()
        require(digest(data) == expected, f"Source differs from the recorded run: {name}")
    return summary

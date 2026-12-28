"""Offline three-way comparison, trace validation, two serial oracles and publication."""
import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import uuid

from device import BLOCK, PROFILE, Recorder, Refusal, exact_keys, fixture, invariant, replay, require

SIDES = ("left", "right")
NAMES = ("base", *SIDES)
CAP = 128 << 20  # bounded local prototype, in-memory snapshots
META_CAP = 4 << 20


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def unique(pairs):
    out = {}
    for k, v in pairs:
        require(k not in out, f"duplicate JSON field {k}")
        out[k] = v
    return out


def load(path):
    try:
        return json.loads(read_file(path, META_CAP), object_pairs_hook=unique)
    except FileNotFoundError:
        raise Refusal(f"missing evidence: {path.name}") from None
    except (ValueError, RecursionError):
        raise Refusal(f"malformed evidence: {path.name}") from None


def read_file(path, cap=CAP, expected=None):
    path = Path(path)
    require(stat.S_ISREG(path.lstat().st_mode), f"regular file required: {path}")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode), "regular files only")
        size = st.st_size
        require(0 < size <= cap, f"invalid size for {path.name} (limit {cap})")
        if expected is not None:
            require(size == expected, f"size mismatch: {path.name}")
        data = f.read(size)
        require(len(data) == size and not f.read(1), f"short or changing read: {path.name}")
        require(st.st_mtime_ns == os.fstat(fd).st_mtime_ns, f"changed during read: {path.name}")
    return data


def ranges(numbers):
    """Coalesce consecutive zero-based block numbers into [start, count] pairs."""
    runs = []
    for i in sorted(numbers):
        if runs and runs[-1][0] + runs[-1][1] == i:
            runs[-1][1] += 1
        else:
            runs.append([i, 1])
    return runs


def scan(base, left, right, report):
    require(len(base) == len(left) == len(right), "unequal disk lengths")
    require(len(base) > 0 and len(base) % BLOCK == 0, "unaligned disk size")
    changes = [set(), set()]
    same = set()
    for pos in range(0, len(base), BLOCK):
        b, a, c = (x[pos:pos+BLOCK] for x in (base, left, right))
        i = pos // BLOCK
        if a != b:
            changes[0].add(i)
        if c != b:
            changes[1].add(i)
        if a == c and a != b:
            same.add(i)
    first, second = changes
    overlap = first & second
    report.update(block_size=BLOCK, image_bytes=len(base), bytes_scanned=3*len(base),
                  changed_blocks=dict(left=len(first), right=len(second), both=len(overlap)),
                  ranges=dict(left=ranges(first-second), right=ranges(second-first),
                              both_identical=ranges(same), both_different=ranges(overlap-same)))
    return changes


def manifest_ok(m):
    exact_keys(m, "profile lineage size block_size base_sha256 programs", "manifest")
    require(m["profile"] == PROFILE, "unsupported or preloaded state")
    require(type(m["lineage"]) is str and len(m["lineage"]) == 32, "missing lineage")
    require(type(m["size"]) is int and 5*BLOCK <= m["size"] <= CAP and m["size"] % BLOCK == 0
            and type(m["block_size"]) is int and m["block_size"] == BLOCK, "bad geometry")
    exact_keys(m["programs"], "left right", "branch plans")
    for side in SIDES:
        require(type(m["programs"][side]) is list, "program must be a list")
    require(len(encode(m)) <= META_CAP, "manifest too large")


def trace(m, side, reads, writes, checksum):
    return dict(side=side, manifest_sha256=digest(encode(m)), complete=True,
                image_sha256=checksum, reads=ranges(reads), writes=ranges(writes))


def prepare(folder, programs, size=64 << 20):
    """Create an immutable-by-contract experiment in a fresh directory."""
    require(0 < size <= CAP, "unsupported fixture size")
    base = fixture(size)
    meta = dict(profile=PROFILE, lineage=uuid.uuid4().hex, size=size, block_size=BLOCK,
                base_sha256=digest(base), programs=programs)
    manifest_ok(meta)
    folder = Path(folder)
    folder.mkdir(mode=0o700)
    (folder / "base.img").write_bytes(base)
    for side in SIDES:
        path = folder / (side + ".img")
        with path.open("x+b") as f:
            require(f.write(base) == size, "short fork")
            runner = Recorder(f, size)
            runner.run(programs[side])
            f.flush()
            os.fsync(f.fileno())
        data = read_file(path, expected=size)
        rec = trace(meta, side, runner.reads, runner.writes, digest(data))
        (folder / (side + ".json")).write_bytes(encode(rec))
        del data
    # A failed build does not have the completion manifest.
    (folder / "manifest.json").write_bytes(encode(meta))
    return meta


def validate(folder, report):
    m = load(folder / "manifest.json")
    manifest_ok(m)
    report["lineage"] = m["lineage"]
    src = [read_file(folder / (n + ".img"), expected=m["size"]) for n in NAMES]
    base = src[0]
    require(digest(base) == m["base_sha256"] and base == fixture(len(base)),
            "stale or foreign base")
    changes = scan(*src, report)
    paths = []
    for i, side in enumerate(SIDES):
        actual = load(folder / (side + ".json"))
        branch = bytearray(base)
        reads, writes = replay(branch, m["programs"][side])
        require(changes[i] <= writes, f"{side}: unaccounted block change")
        require(branch == src[i+1], f"{side}: bytes disagree with recorded program")
        invariant(branch)
        expected = trace(m, side, reads, writes, digest(branch))
        require(encode(actual) == encode(expected), f"{side}: incomplete, stale or inconsistent trace")
        paths.append((reads, writes))
        del branch
    (ra, wa), (rb, wb) = paths
    conflicts = {"both_write": ranges(wa & wb), "left_writes_right_reads": ranges(wa & rb),
                 "right_writes_left_reads": ranges(wb & ra)}
    report["dependencies"] = {k: v for k, v in conflicts.items() if v}
    if report["dependencies"]:
        reason = ", ".join(f"{k} at block {v[0][0]}" for k, v in report["dependencies"].items())
        raise Refusal(reason)
    return src, m, changes


def candidate(src, changes):
    image = bytearray(src[0])
    for branch, dirty in zip(src[1:], changes):
        for index in dirty:
            start = BLOCK * index
            image[start:start+BLOCK] = branch[start:start+BLOCK]
    return image


def prove(output, base, m):
    invariant(output)
    for order in (SIDES, SIDES[::-1]):
        ref = bytearray(base)
        for side in order:
            replay(ref, m["programs"][side])
        require(ref == output, "failed serial replay: " + " then ".join(order))
        del ref


def rename_new(src, dst):
    """Install without clobbering even if a second writer races us."""
    libc = ctypes.CDLL(None, use_errno=True)
    a, b = os.fsencode(src), os.fsencode(dst)
    if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
        rc = libc.renamex_np(a, b, 4)  # RENAME_EXCL
    elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
        rc = libc.renameat2(-100, a, -100, b, 1)  # AT_FDCWD, RENAME_NOREPLACE
    else:
        os.link(src, dst)
        return
    if rc:
        e = ctypes.get_errno()
        if e == errno.EEXIST:
            raise Refusal("output already exists")
        raise OSError(e, os.strerror(e), str(dst))


def merge(folder, out, report, checkpoint=lambda stage: None):
    """The only public name is created after complete independent verification."""
    folder, out = Path(folder), Path(out)
    report.update(bytes_written=0, published=False)
    require(not os.path.lexists(out), "output already exists")
    checkpoint("validation")
    src, m, changes = validate(folder, report)
    image = candidate(src, changes)
    prove(image, src[0], m)
    report["serial_orders_checked"] = 2
    fd, tmp = tempfile.mkstemp(prefix=".tributary-", dir=out.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            for pos in range(0, len(image), BLOCK * 256):
                chunk = image[pos:pos + BLOCK * 256]
                require(f.write(chunk) == len(chunk), "short output write")
                report["bytes_written"] += len(chunk)
                if pos == 0:
                    checkpoint("first_write")
            f.flush()
            checkpoint("before_fsync")
            os.fsync(f.fileno())
        checkpoint("after_fsync")
        actual = read_file(tmp, expected=len(image))
        require(actual == image, "output readback mismatch")
        report["sha256"] = digest(actual)
        checkpoint("before_publish")
        rename_new(tmp, out)
        report["published"] = True
        checkpoint("after_publish")
        parent = os.open(out.parent, os.O_DIRECTORY | os.O_RDONLY)
        try:
            os.fsync(parent)
        finally:
            os.close(parent)
        checkpoint("synced")
    finally:
        Path(tmp).unlink(missing_ok=True)


def verify(folder, out, report):
    src, m, changes = validate(Path(folder), report)
    data = read_file(out, expected=m["size"])
    require(candidate(src, changes) == data, "output differs from three-way comparison")
    prove(data, src[0], m)
    report.update(serial_orders_checked=2, sha256=digest(data))

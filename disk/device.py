"""Closed workload for disposable images. No guest code or ambient reads."""
import struct
from dataclasses import dataclass, field

BLOCK = 4096
U64 = struct.Struct("<Q")
MAX = 2**64 - 1
PROFILE = "fixed-records-v1"


class Refusal(Exception):
    pass


def require(cond, reason):
    if not cond:
        raise Refusal(reason)


def exact_keys(obj, keys, what):
    require(type(obj) is dict and set(obj) == set(keys.split()), f"invalid or incomplete {what}")


def check(op, size):
    """Instructions use byte offsets. All scalar operands are little-endian u64s."""
    fields = {
        "set": "op at value",
        "add": "op at value",
        "off_duty": "op at peer",
        "derive": "op at count source",
        "put": "op at hex",
    }
    require(type(op) is dict and type(op.get("op")) is str, "missing operation")
    name = op["op"]
    require(name in fields, f"unsupported operation {name!r}")
    exact_keys(op, fields[name], name)
    for k, v in op.items():
        if k not in ("op", "hex"):
            require(type(v) is int and 0 <= v <= MAX, f"invalid {name}.{k}")
    width = 8
    if name == "derive":
        require(op["count"] > 0, "empty array")
        width = 8 * op["count"]
    if name == "put":
        raw = op["hex"]
        require(type(raw) is str and raw and len(raw) % 2 == 0 and
                all(c in "0123456789abcdefABCDEF" for c in raw), "invalid byte string")
        width = len(raw) // 2
    require(op["at"] + width <= size, "write outside disk")
    for key in ("source", "peer"):
        if key in op:
            require(op[key] + 8 <= size, "read outside disk")


def blocks(offset, length):
    return range(offset // BLOCK, (offset + length - 1) // BLOCK + 1)


@dataclass
class Recorder:
    """The sole path to the branch image for these four record operations and put."""
    file: object
    size: int
    reads: set = field(default_factory=set)
    writes: set = field(default_factory=set)

    def read(self, offset):
        self.reads.update(blocks(offset, 8))
        self.file.seek(offset)
        b = self.file.read(8)
        require(len(b) == 8, "short read in workload")
        return U64.unpack(b)[0]

    def write(self, offset, data):
        self.writes.update(blocks(offset, len(data)))
        self.file.seek(offset)
        require(self.file.write(data) == len(data), "short write in workload")

    def run(self, ops):
        for op in ops:
            check(op, self.size)
            at, kind = op["at"], op["op"]
            if kind == "put":
                self.write(at, bytes.fromhex(op["hex"]))
            elif kind == "set":
                self.write(at, U64.pack(op["value"]))
            elif kind == "add":
                self.write(at, U64.pack((self.read(at) + op["value"]) & MAX))
            elif kind == "off_duty":
                if self.read(op["peer"]):
                    self.write(at, U64.pack(0))
            elif kind == "derive":
                seed = self.read(op["source"])
                buf = bytearray(op["count"] * 8)
                for j in range(op["count"]):
                    U64.pack_into(buf, 8*j, (seed + at//8 + j) & MAX)
                self.write(at, buf)
            else:
                raise Refusal("unhandled operation")


def replay(image, ops):
    """Independent in-memory reference. Recompute accesses, never trust the trace."""
    reads, writes = set(), set()

    def get(pos):
        reads.add(pos // BLOCK)
        reads.add((pos + 7) // BLOCK)
        return int.from_bytes(image[pos:pos+8], "little")

    def put(pos, data):
        end = pos + len(data)
        writes.update(range(pos // BLOCK, 1 + (end - 1) // BLOCK))
        image[pos:end] = data

    for op in ops:
        check(op, len(image))
        at = op["at"]
        if op["op"] == "derive":
            seed = get(op["source"])
            for pos in range(at, at + 8*op["count"], 8):
                put(pos, ((seed + pos//8) % 2**64).to_bytes(8, "little"))
        elif op["op"] == "off_duty":
            if get(op["peer"]) != 0:
                put(at, bytes(8))
        elif op["op"] == "put":
            put(at, bytes.fromhex(op["hex"]))
        elif op["op"] == "add":
            put(at, ((get(at) + op["value"]) % 2**64).to_bytes(8, "little"))
        elif op["op"] == "set":
            put(at, op["value"].to_bytes(8, "little"))
        else:
            raise Refusal("unknown instruction in replay")
    return reads, writes


def invariant(image):
    # The two duty records must be booleans, with at least one still on duty.
    a, b = (U64.unpack_from(image, i*BLOCK)[0] for i in (1, 2))
    require(a in (0, 1) and b in (0, 1) and a+b > 0, "on-call invariant failed")


def fixture(size):
    require(type(size) is int and size >= 5*BLOCK and size % BLOCK == 0, "bad fixture size")
    raw = bytearray(size)
    U64.pack_into(raw, 0, 10)
    U64.pack_into(raw, BLOCK, 1)
    U64.pack_into(raw, BLOCK*2, 1)
    return raw

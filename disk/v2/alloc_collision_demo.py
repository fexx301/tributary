#!/usr/bin/env python3
"""Prototype a genuine block-allocator collision to justify the v2 design decision.

Two branches start from the same clean bitmap allocator (blocks 0..15 reserved for
superblock/bitmap/inode table; blocks 16+ free). Left creates 'alpha.txt', right
creates 'beta.txt'. Both branches see block 16 free and allocate block 16!
Demonstrates:
  1. Naive block splicing silently corrupts/loses one file.
  2. Strict allocator collision detection MUST refuse before admitting a merge.
"""
import json

BLOCK = 4096


class SimpleBitmapFS:
    def __init__(self, total_blocks: int = 64):
        self.total_blocks = total_blocks
        self.free_bitmap = [False] * 16 + [True] * (total_blocks - 16)
        self.blocks = [bytes(BLOCK) for _ in range(total_blocks)]
        self.inodes: dict[str, int] = {}

    def clone(self) -> "SimpleBitmapFS":
        c = SimpleBitmapFS(self.total_blocks)
        c.free_bitmap = list(self.free_bitmap)
        c.blocks = list(self.blocks)
        c.inodes = dict(self.inodes)
        return c

    def create(self, name: str, payload: bytes) -> int:
        assert len(payload) <= BLOCK and name not in self.inodes
        blk = self.free_bitmap.index(True)
        self.free_bitmap[blk] = False
        self.blocks[blk] = payload + bytes(BLOCK - len(payload))
        self.inodes[name] = blk
        return blk


def run_demo() -> dict:
    base = SimpleBitmapFS(64)
    left = base.clone()
    right = base.clone()

    blk_l = left.create("alpha.txt", b"LEFT_ALPHA_DATA")
    blk_r = right.create("beta.txt", b"RIGHT_BETA_DATA")

    left_dirty = {i for i in range(base.total_blocks) if left.blocks[i] != base.blocks[i]}
    right_dirty = {i for i in range(base.total_blocks) if right.blocks[i] != base.blocks[i]}
    collision = sorted(left_dirty & right_dirty)

    # Show what happens if someone naively splices directory metadata + left-wins data blocks:
    naive_inodes = {**left.inodes, **right.inodes}
    naive_block_16 = left.blocks[blk_l][:15].decode()
    beta_reads_corrupted = (naive_inodes["beta.txt"] == blk_l and naive_block_16 == "LEFT_ALPHA_DATA")

    assert blk_l == blk_r == 16
    assert collision == [16]
    assert beta_reads_corrupted

    return {
        "left_file": "alpha.txt",
        "left_allocated_block": blk_l,
        "right_file": "beta.txt",
        "right_allocated_block": blk_r,
        "colliding_physical_blocks": collision,
        "naive_splice_corrupts_beta": beta_reads_corrupted,
        "naive_beta_observed_bytes": naive_block_16,
        "safe_detector_verdict": "refused: physical allocator collision at block 16",
        "design_conclusion": "Never splice incompatible mutable allocator state; use content-addressed immutable chunks and newly constructed namespace roots in v2.",
    }


if __name__ == "__main__":
    print(json.dumps(run_demo(), indent=2))

// SPDX-License-Identifier: GPL-2.0-only
/*
 * tributary_stable: Native Linux block filesystem implementing Tributary Disk v1
 * deterministic stable-slot layout (stable/layout.py) with VFS-level cumulative
 * block read/write dependency bitmaps, uncached direct-BIO mode, Linux page-cache
 * & dcache mode, enforceable unsupported-op rejections, and atomic epoch freeze/snapshot.
 *
 * Target kernel: Linux 6.18.66 x86-64 (Virtax 0.1.21 pinned guest kernel).
 */
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <crypto/hash.h>
#include <linux/atomic.h>
#include <linux/bio.h>
#include <linux/bitmap.h>
#include <linux/blkdev.h>
#include <linux/buffer_head.h>
#include <linux/capability.h>
#include <linux/dcache.h>
#include <linux/filelock.h>
#include <linux/fs.h>
#include <linux/fs_context.h>
#include <linux/fs_parser.h>
#include <linux/highmem.h>
#include <linux/init.h>
#include <linux/kernel.h>
#include <linux/mm.h>
#include <linux/module.h>
#include <linux/mount.h>
#include <linux/mutex.h>
#include <linux/namei.h>
#include <linux/pagemap.h>
#include <linux/seq_file.h>
#include <linux/slab.h>
#include <linux/statfs.h>
#include <linux/string.h>
#include <linux/uaccess.h>
#include <linux/uio.h>
#include <linux/writeback.h>

#include "tributary_stable_uapi.h"

/* ---- Exact v1 on-disk constants matching stable/layout.py ---- */
#define TRIB_BUILD_ID            "m12-ro-mmap-v1"
#define TRIB_FS_MAGIC            0x54524942UL /* "TRIB" */
#define TRIB_IMAGE_SIZE          (64ULL << 20) /* 67,108,864 bytes */
#define TRIB_BLOCK_SIZE          4096U
#define TRIB_HEADER_BLOCKS       16U
#define TRIB_SLOT_COUNT          1023U
#define TRIB_BLOCKS_PER_SLOT     16U
#define TRIB_META_BLOCKS         1U
#define TRIB_PAYLOAD_BLOCKS      15U
#define TRIB_MAX_PAYLOAD_BYTES   (TRIB_PAYLOAD_BLOCKS * TRIB_BLOCK_SIZE) /* 61,440 */
#define TRIB_MAX_NAME_BYTES      255U
#define TRIB_NAME_FIELD_BYTES    256U
#define TRIB_SLOT_PREFIX_SIZE    68U
#define TRIB_META_DIGEST_OFFSET  (TRIB_SLOT_PREFIX_SIZE + TRIB_NAME_FIELD_BYTES) /* 324 */
#define TRIB_META_END_OFFSET     (TRIB_META_DIGEST_OFFSET + 32U) /* 356 */

#define TRIB_STATE_EMPTY         0U
#define TRIB_STATE_ACTIVE        1U
#define TRIB_STATE_DELETED       2U
#define TRIB_FTYPE_REGULAR       1U

#define TRIB_MAX_DIRS            64
#define TRIB_ROOT_INO            1UL
#define TRIB_FILE_INO_BASE       10000UL

static const u8 TRIB_EMPTY_SHA256[32] = {
	0xe3, 0xb0, 0xc4, 0x42, 0x98, 0xfc, 0x1c, 0x14,
	0x9a, 0xfb, 0xf4, 0xc8, 0x99, 0x6f, 0xb9, 0x24,
	0x27, 0xae, 0x41, 0xe4, 0x64, 0x9b, 0x93, 0x4c,
	0xa4, 0x95, 0x99, 0x1b, 0x78, 0x52, 0xb8, 0x55
};

struct trib_on_disk_header {
	u8     magic[8];          /* "TRIBSTBL" */
	__be32 format_version;    /* 1 */
	u8     bom[4];            /* "BE\0\0" */
	__be64 image_size;        /* 67108864 */
	__be32 block_size;        /* 4096 */
	__be32 header_blocks;     /* 16 */
	__be32 slot_count;        /* 1023 */
	__be32 blocks_per_slot;   /* 16 */
	__be32 meta_blocks;       /* 1 */
	__be32 payload_blocks;    /* 15 */
	__be32 max_payload_bytes; /* 61440 */
	__be32 max_name_bytes;    /* 255 */
	u8     hash_algo[8];      /* "SHA256\0\0" */
} __packed;

struct trib_on_disk_slot_prefix {
	u8     magic[4];          /* "SLOT" */
	__be32 slot;
	u8     state;
	u8     ftype;
	__be16 mode;
	__be32 uid;
	__be32 gid;
	__be32 payload_len;
	__be64 generation;
	u8     payload_sha256[32];
	__be16 name_len;
	__be16 flags;
} __packed;

static_assert(sizeof(struct trib_on_disk_header) == 64);
static_assert(sizeof(struct trib_on_disk_slot_prefix) == 68);

struct trib_slot_meta {
	u32 slot;
	u8  state;
	u16 mode;
	u32 uid;
	u32 gid;
	u32 payload_len;
	u64 generation;
	u8  payload_sha256[32];
	u16 name_len;
	char name[TRIB_NAME_FIELD_BYTES];
};

struct trib_mount_opts {
	u32  mode;
	bool validate_strict;
	bool unsafe_allow_prewarm;
	bool test_io_error;
	char epoch_id[TRIB_EPOCH_ID_MAX];
	char *dirs_raw;
};

struct trib_sb_info {
	struct super_block *sb;
	struct mutex fs_lock;
	struct crypto_shash *sha_tfm;

	u32  mode;
	bool validate_strict;
	bool unsafe_allow_prewarm;
	bool test_io_error;
	bool frozen;
	bool coverage_valid;
	bool epoch_prewarmed;
	u64  epoch_gen;
	char epoch_id[TRIB_EPOCH_ID_MAX];

	/* Immutable declared directory table (index 0 is always root "") */
	int  nr_dirs;
	char dirs[TRIB_MAX_DIRS][TRIB_NAME_FIELD_BYTES];

	/* Monotonic ino counter for regular files */
	atomic64_t next_file_ino;

	/* Cumulative epoch dependency bitmaps (16,384 bits = 2,048 bytes each) */
	DECLARE_BITMAP(read_bmp, TRIB_TOTAL_BLOCKS);
	DECLARE_BITMAP(write_bmp, TRIB_TOTAL_BLOCKS);

	/* Cached-mode slot metadata cache */
	struct trib_slot_meta *slot_cache;
	bool *slot_loaded;
	bool all_slots_loaded;

	/* Reusable scratch buffers under fs_lock */
	u8 *io_block_buf;   /* 4096 B */
	u8 *payload_buf;    /* 61440 B */

	/* Telemetry counters */
	atomic64_t io_errors;
	atomic_t   open_file_count;
	atomic64_t logical_reads;
	atomic64_t logical_writes;
	atomic64_t cache_page_hits;
	atomic64_t cache_page_misses;
	atomic64_t dcache_hits;
	atomic64_t dcache_neg_hits;
	atomic64_t dcache_misses;
	atomic64_t bdev_reads;
	atomic64_t bdev_writes;
	atomic64_t unsupported_ops;
	atomic64_t collisions;

	/* Separate diagnostic deleted history (never fed into combiner decisions) */
	u32 delhist_count;
	struct trib_delhist_entry delhist[TRIB_DELHIST_MAX];
};

struct trib_inode_info {
	bool     is_dir;
	int      dir_idx;
	u32      slot;
	u64      slot_gen;
	u32      disk_nblocks;
	u16      path_len;
	char     path[TRIB_NAME_FIELD_BYTES];
	bool     dirty;
	atomic_t open_count;
	struct inode vfs_inode;
};

static struct kmem_cache *trib_inode_cachep;

static inline struct trib_sb_info *TRIB_SB(struct super_block *sb)
{
	return sb->s_fs_info;
}

static inline struct trib_inode_info *TRIB_I(struct inode *inode)
{
	return container_of(inode, struct trib_inode_info, vfs_inode);
}

static inline u32 trib_slot_meta_block(u32 slot)
{
	return TRIB_HEADER_BLOCKS + slot * TRIB_BLOCKS_PER_SLOT;
}

static inline u32 trib_payload_blocks(u32 len)
{
	return len ? ((len + TRIB_BLOCK_SIZE - 1) / TRIB_BLOCK_SIZE) : 0;
}

static inline void trib_mark_read(struct trib_sb_info *sbi, u32 blk)
{
	if (blk < TRIB_TOTAL_BLOCKS)
		set_bit(blk, sbi->read_bmp);
}

static inline void trib_mark_write(struct trib_sb_info *sbi, u32 blk)
{
	if (blk >= TRIB_HEADER_BLOCKS && blk < TRIB_TOTAL_BLOCKS)
		set_bit(blk, sbi->write_bmp);
}

static void trib_record_delhist(struct trib_sb_info *sbi, u32 slot, u32 action,
				u64 gen, const char *name)
{
	if (sbi->delhist_count < TRIB_DELHIST_MAX) {
		struct trib_delhist_entry *e = &sbi->delhist[sbi->delhist_count++];

		e->slot = slot;
		e->action = action;
		e->generation = gen;
		strscpy(e->name, name, sizeof(e->name));
	}
}

/* ---- SHA-256 via kernel crypto_shash ---- */

static int trib_sha256(struct trib_sb_info *sbi, const void *data, size_t len, u8 out[32])
{
	SHASH_DESC_ON_STACK(desc, sbi->sha_tfm);
	int ret;

	desc->tfm = sbi->sha_tfm;
	ret = crypto_shash_digest(desc, data, len, out);
	shash_desc_zero(desc);
	return ret;
}

/* ---- Canonical UTF-8 path validation & deterministic slot hashing ---- */

static bool trib_valid_utf8(const u8 *s, size_t len)
{
	size_t i = 0;

	while (i < len) {
		u8 c = s[i];

		if (c < 0x80) {
			if (c < 0x20 || c == 0x7f)
				return false;
			i++;
		} else if ((c & 0xe0) == 0xc0) {
			if (i + 1 >= len)
				return false;
			if ((s[i + 1] & 0xc0) != 0x80)
				return false;
			if (c < 0xc2) /* overlong */
				return false;
			i += 2;
		} else if ((c & 0xf0) == 0xe0) {
			u32 cp;

			if (i + 2 >= len)
				return false;
			if ((s[i + 1] & 0xc0) != 0x80 || (s[i + 2] & 0xc0) != 0x80)
				return false;
			cp = ((u32)(c & 0x0f) << 12) | ((u32)(s[i + 1] & 0x3f) << 6) | (s[i + 2] & 0x3f);
			if (cp < 0x800 || (cp >= 0xd800 && cp <= 0xdfff))
				return false;
			i += 3;
		} else if ((c & 0xf8) == 0xf0) {
			u32 cp;

			if (i + 3 >= len)
				return false;
			if ((s[i + 1] & 0xc0) != 0x80 || (s[i + 2] & 0xc0) != 0x80 || (s[i + 3] & 0xc0) != 0x80)
				return false;
			cp = ((u32)(c & 0x07) << 18) | ((u32)(s[i + 1] & 0x3f) << 12) |
			     ((u32)(s[i + 2] & 0x3f) << 6) | (s[i + 3] & 0x3f);
			if (cp < 0x10000 || cp > 0x10ffff)
				return false;
			i += 4;
		} else {
			return false;
		}
	}
	return true;
}

static int trib_validate_name(const char *name, size_t len)
{
	size_t i = 0;

	if (len == 0 || len > TRIB_MAX_NAME_BYTES)
		return -EINVAL;
	if (name[0] == '/' || name[len - 1] == '/')
		return -EINVAL;
	if (!trib_valid_utf8((const u8 *)name, len))
		return -EINVAL;
	while (i < len) {
		size_t start = i;
		size_t clen;

		while (i < len && name[i] != '/') {
			if (name[i] == '\\')
				return -EINVAL;
			i++;
		}
		clen = i - start;
		if (clen == 0) /* "//" */
			return -EINVAL;
		if ((clen == 1 && name[start] == '.') ||
		    (clen == 2 && name[start] == '.' && name[start + 1] == '.'))
			return -EINVAL;
		if (i < len && name[i] == '/')
			i++;
	}
	return 0;
}

static inline u64 trib_get_be64(const u8 *p)
{
	return ((u64)p[0] << 56) | ((u64)p[1] << 48) | ((u64)p[2] << 40) | ((u64)p[3] << 32) |
	       ((u64)p[4] << 24) | ((u64)p[5] << 16) | ((u64)p[6] << 8)  | (u64)p[7];
}

static int trib_slot_for_name(struct trib_sb_info *sbi, const char *name, size_t len, u32 *slot_out)
{
	u8 digest[32];
	u64 prefix;
	int ret;

	ret = trib_validate_name(name, len);
	if (ret)
		return ret;
	ret = trib_sha256(sbi, name, len, digest);
	if (ret)
		return ret;
	prefix = trib_get_be64(digest);
	*slot_out = (u32)(prefix % TRIB_SLOT_COUNT);
	return 0;
}

/* ---- Direct block I/O helpers (bypasses bdev page cache cleanly!) ---- */

static int trib_bio_rw_page(struct trib_sb_info *sbi, u32 blk, struct page *page, bool is_write)
{
	struct bio *bio;
	blk_opf_t op = is_write ? (REQ_OP_WRITE | REQ_SYNC) : (REQ_OP_READ | REQ_SYNC);
	int ret;

	if (blk >= TRIB_TOTAL_BLOCKS)
		return -EIO;
	if (is_write && blk < TRIB_HEADER_BLOCKS) {
		pr_err("attempted write to immutable header block %u\n", blk);
		return -EROFS;
	}

	bio = bio_alloc(sbi->sb->s_bdev, 1, op, GFP_NOFS);
	if (!bio)
		return -ENOMEM;
	bio->bi_iter.bi_sector = (sector_t)blk << 3; /* 8 * 512 = 4096 */
	if (bio_add_page(bio, page, TRIB_BLOCK_SIZE, 0) != TRIB_BLOCK_SIZE) {
		bio_put(bio);
		return -EIO;
	}
	ret = submit_bio_wait(bio);
	bio_put(bio);

	if (ret) {
		atomic64_inc(&sbi->io_errors);
		sbi->coverage_valid = false;
		pr_err("block %s error at block %u: %d\n", is_write ? "write" : "read", blk, ret);
		return ret;
	}
	if (is_write)
		atomic64_inc(&sbi->bdev_writes);
	else
		atomic64_inc(&sbi->bdev_reads);
	return 0;
}

static int trib_read_raw_block(struct trib_sb_info *sbi, u32 blk, u8 *dst)
{
	struct page *page;
	void *kaddr;
	int ret;

	page = alloc_page(GFP_NOFS);
	if (!page)
		return -ENOMEM;
	ret = trib_bio_rw_page(sbi, blk, page, false);
	if (!ret) {
		kaddr = kmap_local_page(page);
		memcpy(dst, kaddr, TRIB_BLOCK_SIZE);
		kunmap_local(kaddr);
	}
	__free_page(page);
	return ret;
}

static int trib_write_raw_block(struct trib_sb_info *sbi, u32 blk, const u8 *src)
{
	struct page *page;
	void *kaddr;
	int ret;

	page = alloc_page(GFP_NOFS);
	if (!page)
		return -ENOMEM;
	kaddr = kmap_local_page(page);
	memcpy(kaddr, src, TRIB_BLOCK_SIZE);
	kunmap_local(kaddr);
	ret = trib_bio_rw_page(sbi, blk, page, true);
	__free_page(page);
	return ret;
}

static bool trib_is_all_zero(const u8 *buf, size_t len)
{
	const u64 *p = (const u64 *)buf;
	size_t words = len / sizeof(u64);
	size_t i;

	for (i = 0; i < words; i++) {
		if (p[i] != 0)
			return false;
	}
	for (i = words * sizeof(u64); i < len; i++) {
		if (buf[i] != 0)
			return false;
	}
	return true;
}

/* ---- Slot metadata encode / decode matching stable/layout.py byte-for-byte ---- */

static int trib_decode_slot_meta(struct trib_sb_info *sbi, u32 slot,
				 const u8 blk[TRIB_BLOCK_SIZE], struct trib_slot_meta *out)
{
	const struct trib_on_disk_slot_prefix *p = (const struct trib_on_disk_slot_prefix *)blk;
	u8 calc_sha[32];
	u32 idx, plen, computed_slot;
	u16 mode, nlen, flags;
	u64 gen;
	int ret;

	memset(out, 0, sizeof(*out));
	out->slot = slot;

	if (trib_is_all_zero(blk, TRIB_BLOCK_SIZE)) {
		out->state = TRIB_STATE_EMPTY;
		return 0;
	}
	if (memcmp(p->magic, "SLOT", 4) != 0)
		return -EINVAL;
	idx = be32_to_cpu(p->slot);
	if (idx != slot)
		return -EINVAL;
	if (p->state != TRIB_STATE_ACTIVE && p->state != TRIB_STATE_DELETED)
		return -EINVAL;
	if (p->ftype != TRIB_FTYPE_REGULAR)
		return -EINVAL;
	mode = be16_to_cpu(p->mode);
	if (mode > 0777)
		return -EINVAL;
	flags = be16_to_cpu(p->flags);
	if (flags != 0)
		return -EINVAL;
	gen = be64_to_cpu(p->generation);
	if (gen < 1)
		return -EINVAL;
	nlen = be16_to_cpu(p->name_len);
	if (nlen < 1 || nlen > TRIB_MAX_NAME_BYTES)
		return -EINVAL;
	if (!trib_is_all_zero(blk + TRIB_SLOT_PREFIX_SIZE + nlen, TRIB_NAME_FIELD_BYTES - nlen))
		return -EINVAL;

	ret = trib_slot_for_name(sbi, (const char *)(blk + TRIB_SLOT_PREFIX_SIZE), nlen, &computed_slot);
	if (ret || computed_slot != slot)
		return -EINVAL;

	ret = trib_sha256(sbi, blk, TRIB_META_DIGEST_OFFSET, calc_sha);
	if (ret)
		return ret;
	if (memcmp(calc_sha, blk + TRIB_META_DIGEST_OFFSET, 32) != 0)
		return -EINVAL;
	if (!trib_is_all_zero(blk + TRIB_META_END_OFFSET, TRIB_BLOCK_SIZE - TRIB_META_END_OFFSET))
		return -EINVAL;

	plen = be32_to_cpu(p->payload_len);
	if (p->state == TRIB_STATE_ACTIVE) {
		if (plen > TRIB_MAX_PAYLOAD_BYTES)
			return -EINVAL;
	} else {
		if (plen != 0 || memcmp(p->payload_sha256, TRIB_EMPTY_SHA256, 32) != 0)
			return -EINVAL;
	}

	out->state = p->state;
	out->mode = mode;
	out->uid = be32_to_cpu(p->uid);
	out->gid = be32_to_cpu(p->gid);
	out->payload_len = plen;
	out->generation = gen;
	memcpy(out->payload_sha256, p->payload_sha256, 32);
	out->name_len = nlen;
	memcpy(out->name, blk + TRIB_SLOT_PREFIX_SIZE, nlen);
	out->name[nlen] = '\0';
	return 0;
}

static int trib_encode_slot_meta(struct trib_sb_info *sbi, const struct trib_slot_meta *m,
				 u8 blk[TRIB_BLOCK_SIZE])
{
	struct trib_on_disk_slot_prefix *p = (struct trib_on_disk_slot_prefix *)blk;
	u8 meta_sha[32];
	int ret;

	memset(blk, 0, TRIB_BLOCK_SIZE);
	memcpy(p->magic, "SLOT", 4);
	p->slot = cpu_to_be32(m->slot);
	p->state = m->state;
	p->ftype = TRIB_FTYPE_REGULAR;
	p->mode = cpu_to_be16(m->mode & 0777);
	p->uid = cpu_to_be32(m->uid);
	p->gid = cpu_to_be32(m->gid);
	p->payload_len = cpu_to_be32(m->payload_len);
	p->generation = cpu_to_be64(m->generation);
	memcpy(p->payload_sha256, m->payload_sha256, 32);
	p->name_len = cpu_to_be16(m->name_len);
	p->flags = 0;
	memcpy(blk + TRIB_SLOT_PREFIX_SIZE, m->name, m->name_len);

	ret = trib_sha256(sbi, blk, TRIB_META_DIGEST_OFFSET, meta_sha);
	if (ret)
		return ret;
	memcpy(blk + TRIB_META_DIGEST_OFFSET, meta_sha, 32);
	return 0;
}

/* ---- Immutable directory policy helpers ---- */

static int trib_find_dir_idx(struct trib_sb_info *sbi, const char *path)
{
	int i;

	for (i = 0; i < sbi->nr_dirs; i++) {
		if (strcmp(sbi->dirs[i], path) == 0)
			return i;
	}
	return -1;
}

static int trib_add_dir_entry(struct trib_sb_info *sbi, const char *dir)
{
	if (trib_find_dir_idx(sbi, dir) >= 0)
		return 0;
	if (sbi->nr_dirs >= TRIB_MAX_DIRS)
		return -ENOSPC;
	strscpy(sbi->dirs[sbi->nr_dirs], dir, TRIB_NAME_FIELD_BYTES);
	sbi->nr_dirs++;
	return 0;
}

static int trib_parse_declared_dirs(struct trib_sb_info *sbi, const char *raw)
{
	char *copy, *cur, *tok;
	int ret = 0, i, j;

	sbi->nr_dirs = 0;
	trib_add_dir_entry(sbi, ""); /* root always index 0 */
	if (!raw || !*raw)
		return 0;

	copy = kstrdup(raw, GFP_KERNEL);
	if (!copy)
		return -ENOMEM;
	cur = copy;
	while ((tok = strsep(&cur, ":")) != NULL) {
		size_t tlen = strlen(tok);
		size_t pos;

		if (tlen == 0 || (tlen == 1 && tok[0] == '.'))
			continue;
		ret = trib_validate_name(tok, tlen);
		if (ret)
			goto out;
		/* Add every ancestor directory canonically */
		for (pos = 0; pos < tlen; pos++) {
			if (tok[pos] == '/') {
				char anc[TRIB_NAME_FIELD_BYTES];

				memcpy(anc, tok, pos);
				anc[pos] = '\0';
				ret = trib_add_dir_entry(sbi, anc);
				if (ret)
					goto out;
			}
		}
		ret = trib_add_dir_entry(sbi, tok);
		if (ret)
			goto out;
	}

	/* Simple insertion sort for entries 1..nr_dirs-1 so inode numbers are deterministic */
	for (i = 1; i < sbi->nr_dirs; i++) {
		char key[TRIB_NAME_FIELD_BYTES];

		strscpy(key, sbi->dirs[i], sizeof(key));
		j = i - 1;
		while (j >= 1 && strcmp(sbi->dirs[j], key) > 0) {
			strscpy(sbi->dirs[j + 1], sbi->dirs[j], TRIB_NAME_FIELD_BYTES);
			j--;
		}
		strscpy(sbi->dirs[j + 1], key, TRIB_NAME_FIELD_BYTES);
	}
out:
	kfree(copy);
	return ret;
}

static int trib_join_path(struct trib_sb_info *sbi, struct inode *dir,
			  const struct qstr *name, char out[TRIB_NAME_FIELD_BYTES],
			  size_t *out_len)
{
	struct trib_inode_info *di = TRIB_I(dir);
	const char *parent;
	size_t plen, total;

	if (!di->is_dir)
		return -ENOTDIR;
	parent = sbi->dirs[di->dir_idx];
	plen = strlen(parent);
	if (plen == 0) {
		if (name->len == 0 || name->len > TRIB_MAX_NAME_BYTES)
			return -EINVAL;
		memcpy(out, name->name, name->len);
		out[name->len] = '\0';
		total = name->len;
	} else {
		total = plen + 1 + name->len;
		if (total > TRIB_MAX_NAME_BYTES)
			return -EINVAL;
		memcpy(out, parent, plen);
		out[plen] = '/';
		memcpy(out + plen + 1, name->name, name->len);
		out[total] = '\0';
	}
	if (trib_validate_name(out, total))
		return -EINVAL;
	*out_len = total;
	return 0;
}

/* ---- Slot metadata load (under fs_lock) ---- */

static int trib_load_slot_meta_locked(struct trib_sb_info *sbi, u32 slot,
				      struct trib_slot_meta *out, bool track_read)
{
	int ret;

	if (track_read)
		trib_mark_read(sbi, trib_slot_meta_block(slot));

	if (sbi->mode == TRIB_MODE_CACHED && sbi->slot_loaded[slot]) {
		*out = sbi->slot_cache[slot];
		return 0;
	}

	ret = trib_read_raw_block(sbi, trib_slot_meta_block(slot), sbi->io_block_buf);
	if (ret)
		return ret;
	ret = trib_decode_slot_meta(sbi, slot, sbi->io_block_buf, out);
	if (ret)
		return ret;
	if (sbi->mode == TRIB_MODE_CACHED) {
		sbi->slot_cache[slot] = *out;
		sbi->slot_loaded[slot] = true;
	}
	return 0;
}

/* ---- Full image & header validation at mount time ---- */

static int trib_validate_header_on_mount(struct trib_sb_info *sbi)
{
	struct trib_on_disk_header *h;
	u8 calc_sha[32];
	u32 blk;
	int ret;

	ret = trib_read_raw_block(sbi, 0, sbi->io_block_buf);
	if (ret)
		return ret;
	h = (struct trib_on_disk_header *)sbi->io_block_buf;
	if (memcmp(h->magic, "TRIBSTBL", 8) != 0 ||
	    be32_to_cpu(h->format_version) != 1 ||
	    memcmp(h->bom, "BE\0\0", 4) != 0 ||
	    be64_to_cpu(h->image_size) != TRIB_IMAGE_SIZE ||
	    be32_to_cpu(h->block_size) != TRIB_BLOCK_SIZE ||
	    be32_to_cpu(h->header_blocks) != TRIB_HEADER_BLOCKS ||
	    be32_to_cpu(h->slot_count) != TRIB_SLOT_COUNT ||
	    be32_to_cpu(h->blocks_per_slot) != TRIB_BLOCKS_PER_SLOT ||
	    be32_to_cpu(h->meta_blocks) != TRIB_META_BLOCKS ||
	    be32_to_cpu(h->payload_blocks) != TRIB_PAYLOAD_BLOCKS ||
	    be32_to_cpu(h->max_payload_bytes) != TRIB_MAX_PAYLOAD_BYTES ||
	    be32_to_cpu(h->max_name_bytes) != TRIB_MAX_NAME_BYTES ||
	    memcmp(h->hash_algo, "SHA256\0\0", 8) != 0) {
		pr_err("header magic/geometry mismatch\n");
		return -EINVAL;
	}
	ret = trib_sha256(sbi, sbi->io_block_buf, 64, calc_sha);
	if (ret)
		return ret;
	if (memcmp(calc_sha, sbi->io_block_buf + 64, 32) != 0) {
		pr_err("header SHA-256 mismatch\n");
		return -EINVAL;
	}
	if (!trib_is_all_zero(sbi->io_block_buf + 96, TRIB_BLOCK_SIZE - 96)) {
		pr_err("non-zero header tail in block 0\n");
		return -EINVAL;
	}
	for (blk = 1; blk < TRIB_HEADER_BLOCKS; blk++) {
		ret = trib_read_raw_block(sbi, blk, sbi->io_block_buf);
		if (ret)
			return ret;
		if (!trib_is_all_zero(sbi->io_block_buf, TRIB_BLOCK_SIZE)) {
			pr_err("non-zero header padding in block %u\n", blk);
			return -EINVAL;
		}
	}
	return 0;
}

static int trib_validate_all_slots_on_mount(struct trib_sb_info *sbi)
{
	u32 s, i;
	int ret;

	for (s = 0; s < TRIB_SLOT_COUNT; s++) {
		struct trib_slot_meta meta;
		u32 mblk = trib_slot_meta_block(s);

		ret = trib_read_raw_block(sbi, mblk, sbi->io_block_buf);
		if (ret)
			return ret;
		ret = trib_decode_slot_meta(sbi, s, sbi->io_block_buf, &meta);
		if (ret) {
			pr_err("slot %u: corrupt metadata block\n", s);
			return -EINVAL;
		}
		if (meta.state == TRIB_STATE_EMPTY || meta.state == TRIB_STATE_DELETED) {
			for (i = 0; i < TRIB_PAYLOAD_BLOCKS; i++) {
				ret = trib_read_raw_block(sbi, mblk + 1 + i, sbi->io_block_buf);
				if (ret)
					return ret;
				if (!trib_is_all_zero(sbi->io_block_buf, TRIB_BLOCK_SIZE)) {
					pr_err("slot %u: non-zero orphaned payload block %u\n", s, mblk + 1 + i);
					return -EINVAL;
				}
			}
			continue;
		}

		/* Active slot: check declared directory policy & file/dir collision */
		if (trib_find_dir_idx(sbi, meta.name) >= 0) {
			pr_err("slot %u: file %s collides with declared directory\n", s, meta.name);
			return -EINVAL;
		}
		{
			char parent[TRIB_NAME_FIELD_BYTES];
			const char *slash = strrchr(meta.name, '/');

			if (slash) {
				size_t plen = slash - meta.name;

				memcpy(parent, meta.name, plen);
				parent[plen] = '\0';
			} else {
				parent[0] = '\0';
			}
			if (trib_find_dir_idx(sbi, parent) < 0) {
				pr_err("slot %u: file %s resides in undeclared dir '%s'\n", s, meta.name, parent);
				return -EINVAL;
			}
		}

		/* Check payload SHA-256 and zero tail across all 15 payload blocks */
		{
			u32 nblocks = trib_payload_blocks(meta.payload_len);
			u8 calc_sha[32];

			for (i = 0; i < nblocks; i++) {
				ret = trib_read_raw_block(sbi, mblk + 1 + i, sbi->payload_buf + i * TRIB_BLOCK_SIZE);
				if (ret)
					return ret;
			}
			if (nblocks > 0) {
				u32 tail_off = meta.payload_len;
				u32 region_len = nblocks * TRIB_BLOCK_SIZE;

				if (tail_off < region_len &&
				    !trib_is_all_zero(sbi->payload_buf + tail_off, region_len - tail_off)) {
					pr_err("slot %u (%s): non-zero payload tail\n", s, meta.name);
					return -EINVAL;
				}
			}
			for (i = nblocks; i < TRIB_PAYLOAD_BLOCKS; i++) {
				ret = trib_read_raw_block(sbi, mblk + 1 + i, sbi->io_block_buf);
				if (ret)
					return ret;
				if (!trib_is_all_zero(sbi->io_block_buf, TRIB_BLOCK_SIZE)) {
					pr_err("slot %u (%s): non-zero trailing payload block %u\n", s, meta.name, i);
					return -EINVAL;
				}
			}
			ret = trib_sha256(sbi, sbi->payload_buf, meta.payload_len, calc_sha);
			if (ret)
				return ret;
			if (memcmp(calc_sha, meta.payload_sha256, 32) != 0) {
				pr_err("slot %u (%s): payload SHA-256 mismatch\n", s, meta.name);
				return -EINVAL;
			}
		}
	}
	return 0;
}

/* ---- Forward declarations of ops tables ---- */
static const struct inode_operations trib_dir_iops;
static const struct file_operations trib_dir_fops;
static const struct inode_operations trib_file_iops;
static const struct file_operations trib_uncached_fops;
static const struct file_operations trib_cached_fops;
static const struct address_space_operations trib_aops;
static const struct dentry_operations trib_dops;
static const struct super_operations trib_sops;

/* ---- Commit one cached/dirty regular inode to disk (under fs_lock!) ---- */

static int trib_commit_inode_locked(struct inode *inode)
{
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	struct trib_inode_info *ti = TRIB_I(inode);
	struct address_space *mapping = inode->i_mapping;
	u32 mblk, plen, new_blocks, i;
	struct folio *wb_folios[TRIB_PAYLOAD_BLOCKS] = { NULL };
	struct trib_slot_meta meta;
	u8 psha[32];
	int ret = 0;

	if (ti->is_dir || !ti->dirty)
		return 0;

	mblk = trib_slot_meta_block(ti->slot);
	plen = (u32)i_size_read(inode);
	if (plen > TRIB_MAX_PAYLOAD_BYTES)
		return -EFBIG;
	new_blocks = trib_payload_blocks(plen);

	memset(sbi->payload_buf, 0, new_blocks * TRIB_BLOCK_SIZE);

	for (i = 0; i < new_blocks; i++) {
		struct folio *folio = read_mapping_folio(mapping, i, NULL);
		void *kaddr;

		if (IS_ERR(folio)) {
			ret = PTR_ERR(folio);
			goto out_end_wb;
		}
		folio_lock(folio);
		kaddr = kmap_local_folio(folio, 0);
		memcpy(sbi->payload_buf + i * TRIB_BLOCK_SIZE, kaddr, TRIB_BLOCK_SIZE);
		kunmap_local(kaddr);
		if (folio_test_dirty(folio)) {
			folio_clear_dirty_for_io(folio);
			folio_start_writeback(folio);
			folio_get(folio);
			wb_folios[i] = folio;
		}
		folio_unlock(folio);
		folio_put(folio);
	}

	/* Ensure canonical zero tail beyond payload_len */
	if (new_blocks > 0 && plen < new_blocks * TRIB_BLOCK_SIZE)
		memset(sbi->payload_buf + plen, 0, new_blocks * TRIB_BLOCK_SIZE - plen);

	ret = trib_sha256(sbi, sbi->payload_buf, plen, psha);
	if (ret)
		goto out_end_wb;

	/* Write active payload blocks first */
	for (i = 0; i < new_blocks; i++) {
		trib_mark_write(sbi, mblk + 1 + i);
		ret = trib_write_raw_block(sbi, mblk + 1 + i, sbi->payload_buf + i * TRIB_BLOCK_SIZE);
		if (ret)
			goto out_end_wb;
	}

	/* Zero any shrunk trailing payload blocks previously occupied on disk */
	if (ti->disk_nblocks > new_blocks) {
		memset(sbi->io_block_buf, 0, TRIB_BLOCK_SIZE);
		for (i = new_blocks; i < ti->disk_nblocks; i++) {
			trib_mark_write(sbi, mblk + 1 + i);
			ret = trib_write_raw_block(sbi, mblk + 1 + i, sbi->io_block_buf);
			if (ret)
				goto out_end_wb;
		}
	}

	/* Encode and write slot metadata block LAST */
	memset(&meta, 0, sizeof(meta));
	meta.slot = ti->slot;
	meta.state = TRIB_STATE_ACTIVE;
	meta.mode = inode->i_mode & 0777;
	meta.uid = from_kuid(&init_user_ns, inode->i_uid);
	meta.gid = from_kgid(&init_user_ns, inode->i_gid);
	meta.payload_len = plen;
	meta.generation = ti->slot_gen;
	memcpy(meta.payload_sha256, psha, 32);
	meta.name_len = ti->path_len;
	memcpy(meta.name, ti->path, ti->path_len);
	meta.name[ti->path_len] = '\0';

	ret = trib_encode_slot_meta(sbi, &meta, sbi->io_block_buf);
	if (ret)
		goto out_end_wb;
	trib_mark_write(sbi, mblk);
	ret = trib_write_raw_block(sbi, mblk, sbi->io_block_buf);
	if (ret)
		goto out_end_wb;

	ti->disk_nblocks = new_blocks;
	ti->dirty = false;
	if (sbi->mode == TRIB_MODE_CACHED) {
		sbi->slot_cache[ti->slot] = meta;
		sbi->slot_loaded[ti->slot] = true;
	}

out_end_wb:
	for (i = 0; i < TRIB_PAYLOAD_BLOCKS; i++) {
		if (wb_folios[i]) {
			folio_end_writeback(wb_folios[i]);
			folio_put(wb_folios[i]);
		}
	}
	return ret;
}

/* ---- Direct uncached whole-slot write helper (under fs_lock) ---- */

static int trib_uncached_write_slot_locked(struct trib_sb_info *sbi, struct inode *inode,
					   const u8 *data, u32 plen)
{
	struct trib_inode_info *ti = TRIB_I(inode);
	u32 mblk = trib_slot_meta_block(ti->slot);
	u32 new_blocks = trib_payload_blocks(plen);
	u32 i;
	struct trib_slot_meta meta;
	u8 psha[32];
	int ret;

	ret = trib_sha256(sbi, data, plen, psha);
	if (ret)
		return ret;

	for (i = 0; i < new_blocks; i++) {
		u32 off = i * TRIB_BLOCK_SIZE;
		u32 chunk = min_t(u32, TRIB_BLOCK_SIZE, plen - off);

		memset(sbi->io_block_buf, 0, TRIB_BLOCK_SIZE);
		memcpy(sbi->io_block_buf, data + off, chunk);
		trib_mark_write(sbi, mblk + 1 + i);
		ret = trib_write_raw_block(sbi, mblk + 1 + i, sbi->io_block_buf);
		if (ret)
			return ret;
	}
	if (ti->disk_nblocks > new_blocks) {
		memset(sbi->io_block_buf, 0, TRIB_BLOCK_SIZE);
		for (i = new_blocks; i < ti->disk_nblocks; i++) {
			trib_mark_write(sbi, mblk + 1 + i);
			ret = trib_write_raw_block(sbi, mblk + 1 + i, sbi->io_block_buf);
			if (ret)
				return ret;
		}
	}

	memset(&meta, 0, sizeof(meta));
	meta.slot = ti->slot;
	meta.state = TRIB_STATE_ACTIVE;
	meta.mode = inode->i_mode & 0777;
	meta.uid = from_kuid(&init_user_ns, inode->i_uid);
	meta.gid = from_kgid(&init_user_ns, inode->i_gid);
	meta.payload_len = plen;
	meta.generation = ti->slot_gen;
	memcpy(meta.payload_sha256, psha, 32);
	meta.name_len = ti->path_len;
	memcpy(meta.name, ti->path, ti->path_len);
	meta.name[ti->path_len] = '\0';

	ret = trib_encode_slot_meta(sbi, &meta, sbi->io_block_buf);
	if (ret)
		return ret;
	trib_mark_write(sbi, mblk);
	ret = trib_write_raw_block(sbi, mblk, sbi->io_block_buf);
	if (ret)
		return ret;

	ti->disk_nblocks = new_blocks;
	ti->dirty = false;
	return 0;
}

/* ---- Inode construction & lookup ---- */

struct trib_iget_key {
	u32 slot;
	u64 slot_gen;
};

static int trib_iget_test(struct inode *inode, void *data)
{
	struct trib_inode_info *ti = TRIB_I(inode);
	struct trib_iget_key *k = data;

	return !ti->is_dir && ti->slot == k->slot && ti->slot_gen == k->slot_gen;
}

static int trib_iget_set(struct inode *inode, void *data)
{
	struct trib_inode_info *ti = TRIB_I(inode);
	struct trib_iget_key *k = data;

	ti->is_dir = false;
	ti->slot = k->slot;
	ti->slot_gen = k->slot_gen;
	inode->i_ino = atomic64_inc_return(&TRIB_SB(inode->i_sb)->next_file_ino);
	return 0;
}

static void trib_init_zero_timestamps(struct inode *inode)
{
	struct timespec64 zero = { .tv_sec = 0, .tv_nsec = 0 };

	inode_set_atime_to_ts(inode, zero);
	inode_set_mtime_to_ts(inode, zero);
	inode_set_ctime_to_ts(inode, zero);
}

static struct inode *trib_get_dir_inode(struct super_block *sb, int dir_idx)
{
	struct inode *inode = iget_locked(sb, TRIB_ROOT_INO + dir_idx);

	if (!inode)
		return ERR_PTR(-ENOMEM);
	if (inode->i_state & I_NEW) {
		struct trib_inode_info *ti = TRIB_I(inode);

		ti->is_dir = true;
		ti->dir_idx = dir_idx;
		inode->i_mode = S_IFDIR | 0755;
		inode->i_uid = GLOBAL_ROOT_UID;
		inode->i_gid = GLOBAL_ROOT_GID;
		set_nlink(inode, 2);
		inode->i_size = TRIB_BLOCK_SIZE;
		inode->i_op = &trib_dir_iops;
		inode->i_fop = &trib_dir_fops;
		trib_init_zero_timestamps(inode);
		unlock_new_inode(inode);
	}
	return inode;
}

static struct inode *trib_get_file_inode(struct super_block *sb, const struct trib_slot_meta *meta)
{
	struct trib_sb_info *sbi = TRIB_SB(sb);
	struct trib_iget_key key = { .slot = meta->slot, .slot_gen = meta->generation };
	unsigned long hash = (unsigned long)meta->slot ^ (unsigned long)(meta->generation * 2654435761UL);
	struct inode *inode = iget5_locked(sb, hash, trib_iget_test, trib_iget_set, &key);

	if (!inode)
		return ERR_PTR(-ENOMEM);
	if (inode->i_state & I_NEW) {
		struct trib_inode_info *ti = TRIB_I(inode);

		ti->disk_nblocks = trib_payload_blocks(meta->payload_len);
		ti->path_len = meta->name_len;
		memcpy(ti->path, meta->name, meta->name_len);
		ti->path[meta->name_len] = '\0';
		ti->dirty = false;
		atomic_set(&ti->open_count, 0);

		inode->i_mode = S_IFREG | (meta->mode & 0777);
		inode->i_uid = make_kuid(&init_user_ns, meta->uid);
		inode->i_gid = make_kgid(&init_user_ns, meta->gid);
		set_nlink(inode, 1);
		inode->i_size = meta->payload_len;
		inode->i_op = &trib_file_iops;
		inode->i_fop = (sbi->mode == TRIB_MODE_CACHED) ? &trib_cached_fops : &trib_uncached_fops;
		inode->i_mapping->a_ops = &trib_aops;
		trib_init_zero_timestamps(inode);
		unlock_new_inode(inode);
	}
	return inode;
}

/* ---- Dentry revalidation (captures positive & negative dcache hits!) ---- */

static int trib_d_revalidate(struct inode *dir, const struct qstr *name,
			     struct dentry *dentry, unsigned int flags)
{
	struct trib_sb_info *sbi = TRIB_SB(dentry->d_sb);
	uintptr_t tag;

	if (sbi->mode == TRIB_MODE_UNCACHED) {
		if (flags & LOOKUP_RCU)
			return -ECHILD;
		return 0; /* force full lookup in uncached mode */
	}

	tag = (uintptr_t)READ_ONCE(dentry->d_fsdata);
	if (tag == 0)
		return 1; /* immutable declared directory */

	if (tag <= TRIB_SLOT_COUNT) {
		u32 slot = (u32)(tag - 1);

		/* If a negative dentry's slot was later reused by a colliding file, force lookup -> EIO/ENOSPC */
		if (d_really_is_negative(dentry) &&
		    READ_ONCE(sbi->slot_loaded[slot]) &&
		    READ_ONCE(sbi->slot_cache[slot].state) == TRIB_STATE_ACTIVE) {
			if (flags & LOOKUP_RCU)
				return -ECHILD;
			return 0;
		}
		/* Lock-free, RCU-safe logical dependency recording on dcache hit! */
		trib_mark_read(sbi, trib_slot_meta_block(slot));
		if (d_really_is_negative(dentry))
			atomic64_inc(&sbi->dcache_neg_hits);
		else
			atomic64_inc(&sbi->dcache_hits);
	}
	return 1;
}

static const struct dentry_operations trib_dops = {
	.d_revalidate = trib_d_revalidate,
};

/* ---- Directory inode operations ---- */

static struct dentry *trib_lookup(struct inode *dir, struct dentry *dentry, unsigned int flags)
{
	struct trib_sb_info *sbi = TRIB_SB(dir->i_sb);
	char full[TRIB_NAME_FIELD_BYTES];
	size_t flen;
	int dir_idx, ret;
	u32 slot;
	struct trib_slot_meta meta;
	struct inode *inode = NULL;

	atomic64_inc(&sbi->dcache_misses);

	ret = trib_join_path(sbi, dir, &dentry->d_name, full, &flen);
	if (ret) {
		atomic64_inc(&sbi->unsupported_ops);
		return ERR_PTR(ret);
	}

	dir_idx = trib_find_dir_idx(sbi, full);
	if (dir_idx >= 0) {
		WRITE_ONCE(dentry->d_fsdata, NULL);
		inode = trib_get_dir_inode(dir->i_sb, dir_idx);
		if (IS_ERR(inode))
			return ERR_CAST(inode);
		return d_splice_alias(inode, dentry);
	}

	ret = trib_slot_for_name(sbi, full, flen, &slot);
	if (ret)
		return ERR_PTR(ret);

	mutex_lock(&sbi->fs_lock);
	ret = trib_load_slot_meta_locked(sbi, slot, &meta, true);
	if (ret) {
		mutex_unlock(&sbi->fs_lock);
		return ERR_PTR(ret);
	}
	if (meta.state == TRIB_STATE_ACTIVE) {
		if (meta.name_len != flen || memcmp(meta.name, full, flen) != 0) {
			/* Slot collision! NEVER turn into ENOENT or negative dentry! */
			atomic64_inc(&sbi->collisions);
			mutex_unlock(&sbi->fs_lock);
			return ERR_PTR((flags & LOOKUP_CREATE) ? -ENOSPC : -EIO);
		}
		inode = trib_get_file_inode(dir->i_sb, &meta);
		mutex_unlock(&sbi->fs_lock);
		if (IS_ERR(inode))
			return ERR_CAST(inode);
		WRITE_ONCE(dentry->d_fsdata, (void *)(uintptr_t)(slot + 1));
		return d_splice_alias(inode, dentry);
	}
	mutex_unlock(&sbi->fs_lock);

	/* Absent file: store slot+1 in d_fsdata so negative dentry hits record read_bmp! */
	WRITE_ONCE(dentry->d_fsdata, (void *)(uintptr_t)(slot + 1));
	return d_splice_alias(NULL, dentry);
}

static int trib_create(struct mnt_idmap *idmap, struct inode *dir,
		       struct dentry *dentry, umode_t mode, bool excl)
{
	struct trib_sb_info *sbi = TRIB_SB(dir->i_sb);
	char full[TRIB_NAME_FIELD_BYTES];
	size_t flen;
	u32 slot, mblk;
	struct trib_slot_meta existing, created;
	struct inode *inode;
	int ret;

	if (sbi->frozen || sb_rdonly(dir->i_sb))
		return -EROFS;
	if (mode & 07000) {
		atomic64_inc(&sbi->unsupported_ops);
		return -EOPNOTSUPP;
	}
	ret = trib_join_path(sbi, dir, &dentry->d_name, full, &flen);
	if (ret)
		return ret;
	if (trib_find_dir_idx(sbi, full) >= 0)
		return -EEXIST;
	ret = trib_slot_for_name(sbi, full, flen, &slot);
	if (ret)
		return ret;

	mblk = trib_slot_meta_block(slot);
	mutex_lock(&sbi->fs_lock);
	if (sbi->frozen) {
		mutex_unlock(&sbi->fs_lock);
		return -EROFS;
	}
	ret = trib_load_slot_meta_locked(sbi, slot, &existing, true);
	if (ret) {
		mutex_unlock(&sbi->fs_lock);
		return ret;
	}
	if (existing.state == TRIB_STATE_ACTIVE) {
		if (existing.name_len != flen || memcmp(existing.name, full, flen) != 0) {
			atomic64_inc(&sbi->collisions);
			mutex_unlock(&sbi->fs_lock);
			return -ENOSPC;
		}
		mutex_unlock(&sbi->fs_lock);
		return -EEXIST;
	}

	memset(&created, 0, sizeof(created));
	created.slot = slot;
	created.state = TRIB_STATE_ACTIVE;
	created.mode = mode & 0777;
	created.uid = from_kuid(&init_user_ns, current_fsuid());
	created.gid = from_kgid(&init_user_ns, current_fsgid());
	created.payload_len = 0;
	created.generation = (existing.state == TRIB_STATE_DELETED) ? (existing.generation + 1) : 1;
	memcpy(created.payload_sha256, TRIB_EMPTY_SHA256, 32);
	created.name_len = (u16)flen;
	memcpy(created.name, full, flen);
	created.name[flen] = '\0';

	if (existing.state == TRIB_STATE_DELETED &&
	    (existing.name_len != flen || memcmp(existing.name, full, flen) != 0)) {
		trib_record_delhist(sbi, slot, 2, created.generation, full);
	}

	trib_mark_write(sbi, mblk);
	atomic64_inc(&sbi->logical_writes);

	inode = trib_get_file_inode(dir->i_sb, &created);
	if (IS_ERR(inode)) {
		mutex_unlock(&sbi->fs_lock);
		return PTR_ERR(inode);
	}

	if (sbi->mode == TRIB_MODE_UNCACHED) {
		ret = trib_uncached_write_slot_locked(sbi, inode, sbi->payload_buf, 0);
		if (ret) {
			mutex_unlock(&sbi->fs_lock);
			iput(inode);
			return ret;
		}
	} else {
		TRIB_I(inode)->dirty = true;
		sbi->slot_cache[slot] = created;
		sbi->slot_loaded[slot] = true;
		mark_inode_dirty(inode);
	}

	mutex_unlock(&sbi->fs_lock);
	WRITE_ONCE(dentry->d_fsdata, (void *)(uintptr_t)(slot + 1));
	d_instantiate(dentry, inode);
	return 0;
}

static int trib_unlink(struct inode *dir, struct dentry *dentry)
{
	struct trib_sb_info *sbi = TRIB_SB(dir->i_sb);
	struct inode *inode = d_inode(dentry);
	struct trib_inode_info *ti;
	struct trib_slot_meta meta, tomb;
	u32 mblk, prev_blocks, i;
	int ret;

	if (sbi->frozen || sb_rdonly(dir->i_sb))
		return -EROFS;
	if (!inode)
		return -ENOENT;
	ti = TRIB_I(inode);
	if (ti->is_dir)
		return -EISDIR;
	if (atomic_read(&ti->open_count) > 0) {
		atomic64_inc(&sbi->unsupported_ops);
		return -EBUSY;
	}

	mblk = trib_slot_meta_block(ti->slot);
	mutex_lock(&sbi->fs_lock);
	if (sbi->frozen) {
		mutex_unlock(&sbi->fs_lock);
		return -EROFS;
	}
	ret = trib_load_slot_meta_locked(sbi, ti->slot, &meta, true);
	if (ret) {
		mutex_unlock(&sbi->fs_lock);
		return ret;
	}
	if (meta.state != TRIB_STATE_ACTIVE ||
	    meta.name_len != ti->path_len ||
	    memcmp(meta.name, ti->path, ti->path_len) != 0) {
		mutex_unlock(&sbi->fs_lock);
		return -ENOENT;
	}

	prev_blocks = max(trib_payload_blocks(meta.payload_len), ti->disk_nblocks);
	memset(sbi->io_block_buf, 0, TRIB_BLOCK_SIZE);
	for (i = 0; i < prev_blocks; i++) {
		trib_mark_write(sbi, mblk + 1 + i);
		ret = trib_write_raw_block(sbi, mblk + 1 + i, sbi->io_block_buf);
		if (ret) {
			mutex_unlock(&sbi->fs_lock);
			return ret;
		}
	}

	memset(&tomb, 0, sizeof(tomb));
	tomb.slot = ti->slot;
	tomb.state = TRIB_STATE_DELETED;
	tomb.mode = 0;
	tomb.uid = 0;
	tomb.gid = 0;
	tomb.payload_len = 0;
	tomb.generation = max(meta.generation, ti->slot_gen) + 1;
	memcpy(tomb.payload_sha256, TRIB_EMPTY_SHA256, 32);
	tomb.name_len = ti->path_len;
	memcpy(tomb.name, ti->path, ti->path_len);
	tomb.name[ti->path_len] = '\0';

	ret = trib_encode_slot_meta(sbi, &tomb, sbi->io_block_buf);
	if (ret) {
		mutex_unlock(&sbi->fs_lock);
		return ret;
	}
	trib_mark_write(sbi, mblk);
	ret = trib_write_raw_block(sbi, mblk, sbi->io_block_buf);
	if (ret) {
		mutex_unlock(&sbi->fs_lock);
		return ret;
	}

	ti->dirty = false;
	ti->disk_nblocks = 0;
	ti->slot_gen = tomb.generation;
	if (sbi->mode == TRIB_MODE_CACHED) {
		sbi->slot_cache[ti->slot] = tomb;
		sbi->slot_loaded[ti->slot] = true;
	}
	trib_record_delhist(sbi, ti->slot, 1, tomb.generation, ti->path);
	atomic64_inc(&sbi->logical_writes);
	mutex_unlock(&sbi->fs_lock);

	truncate_inode_pages(&inode->i_data, 0);
	drop_nlink(inode);
	remove_inode_hash(inode);
	return 0;
}

/* ---- Explicitly rejected unsupported directory operations ---- */

static int trib_reject_link(struct dentry *old, struct inode *dir, struct dentry *new)
{
	atomic64_inc(&TRIB_SB(dir->i_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

static int trib_reject_symlink(struct mnt_idmap *idmap, struct inode *dir,
			       struct dentry *dentry, const char *symname)
{
	atomic64_inc(&TRIB_SB(dir->i_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

static struct dentry *trib_reject_mkdir(struct mnt_idmap *idmap, struct inode *dir,
					struct dentry *dentry, umode_t mode)
{
	atomic64_inc(&TRIB_SB(dir->i_sb)->unsupported_ops);
	return ERR_PTR(-EOPNOTSUPP);
}

static int trib_reject_rmdir(struct inode *dir, struct dentry *dentry)
{
	atomic64_inc(&TRIB_SB(dir->i_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

static int trib_reject_mknod(struct mnt_idmap *idmap, struct inode *dir,
			     struct dentry *dentry, umode_t mode, dev_t rdev)
{
	atomic64_inc(&TRIB_SB(dir->i_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

static int trib_reject_rename(struct mnt_idmap *idmap, struct inode *old_dir,
			      struct dentry *old_dentry, struct inode *new_dir,
			      struct dentry *new_dentry, unsigned int flags)
{
	atomic64_inc(&TRIB_SB(old_dir->i_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

static int trib_dir_setattr(struct mnt_idmap *idmap, struct dentry *dentry, struct iattr *attr)
{
	atomic64_inc(&TRIB_SB(dentry->d_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

static const struct inode_operations trib_dir_iops = {
	.lookup  = trib_lookup,
	.create  = trib_create,
	.unlink  = trib_unlink,
	.link    = trib_reject_link,
	.symlink = trib_reject_symlink,
	.mkdir   = trib_reject_mkdir,
	.rmdir   = trib_reject_rmdir,
	.mknod   = trib_reject_mknod,
	.rename  = trib_reject_rename,
	.setattr = trib_dir_setattr,
};

/* ---- Directory file operations (listing + epoch control ioctls!) ---- */

static int trib_dir_open(struct inode *inode, struct file *file)
{
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);

	/*
	 * Note: DO NOT mark all 1,023 metadata blocks merely on open() because
	 * the controller opens the root directory solely to invoke epoch ioctls
	 * (FREEZE / GET_SNAPSHOT)! All 1,023 metadata blocks are marked on the
	 * very first iterate_shared (readdir/getdents) call, even for a partial read!
	 */
	(void)sbi;
	return 0;
}

static int trib_dir_iterate(struct file *file, struct dir_context *ctx)
{
	struct inode *inode = file_inode(file);
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	const char *dir_path = sbi->dirs[TRIB_I(inode)->dir_idx];
	size_t dir_len = strlen(dir_path);
	u32 s;
	int i;
	loff_t entry_idx = 2;

	if (!dir_emit_dots(file, ctx))
		return 0;

	/* M11.2 invariant: ANY listing (including partial!) observes ALL 1,023 slot metadata blocks! */
	for (s = 0; s < TRIB_SLOT_COUNT; s++)
		trib_mark_read(sbi, trib_slot_meta_block(s));

	/* 1. Direct declared subdirectories */
	for (i = 1; i < sbi->nr_dirs; i++) {
		const char *d = sbi->dirs[i];
		const char *child;

		if (dir_len == 0) {
			if (strchr(d, '/') != NULL)
				continue;
			child = d;
		} else {
			if (strncmp(d, dir_path, dir_len) != 0 || d[dir_len] != '/')
				continue;
			child = d + dir_len + 1;
			if (strchr(child, '/') != NULL)
				continue;
		}
		if (ctx->pos <= entry_idx) {
			if (!dir_emit(ctx, child, strlen(child), TRIB_ROOT_INO + i, DT_DIR))
				return 0;
			ctx->pos = entry_idx + 1;
		}
		entry_idx++;
	}

	/* 2. Direct active regular files in slots 0..1022 */
	mutex_lock(&sbi->fs_lock);
	for (s = 0; s < TRIB_SLOT_COUNT; s++) {
		struct trib_slot_meta meta;
		const char *rel;
		int ret;

		ret = trib_load_slot_meta_locked(sbi, s, &meta, true);
		if (ret) {
			mutex_unlock(&sbi->fs_lock);
			return ret;
		}
		if (meta.state != TRIB_STATE_ACTIVE)
			continue;
		if (dir_len == 0) {
			if (strchr(meta.name, '/') != NULL)
				continue;
			rel = meta.name;
		} else {
			if (strncmp(meta.name, dir_path, dir_len) != 0 || meta.name[dir_len] != '/')
				continue;
			rel = meta.name + dir_len + 1;
			if (strchr(rel, '/') != NULL)
				continue;
		}
		if (ctx->pos <= entry_idx) {
			if (!dir_emit(ctx, rel, strlen(rel), TRIB_FILE_INO_BASE + s, DT_REG)) {
				mutex_unlock(&sbi->fs_lock);
				return 0;
			}
			ctx->pos = entry_idx + 1;
		}
		entry_idx++;
	}
	if (sbi->mode == TRIB_MODE_CACHED)
		sbi->all_slots_loaded = true;
	mutex_unlock(&sbi->fs_lock);
	return 0;
}

static long trib_dir_ioctl(struct file *file, unsigned int cmd, unsigned long arg)
{
	struct super_block *sb = file_inode(file)->i_sb;
	struct trib_sb_info *sbi = TRIB_SB(sb);
	int ret = 0;

	if (!capable(CAP_SYS_ADMIN))
		return -EPERM;

	switch (cmd) {
	case TRIB_IOC_FREEZE: {
		/* First check no open workload file handles remain */
		if (atomic_read(&sbi->open_file_count) > 0)
			return -EBUSY;
		/* Flush all dirty cached inodes/pages cleanly under s_umount without holding fs_lock */
		down_read(&sb->s_umount);
		sync_inodes_sb(sb);
		up_read(&sb->s_umount);
		mutex_lock(&sbi->fs_lock);
		if (atomic_read(&sbi->open_file_count) > 0) {
			mutex_unlock(&sbi->fs_lock);
			return -EBUSY;
		}
		sbi->frozen = true;
		if (!sb_rdonly(sb)) {
			ret = blkdev_issue_flush(sb->s_bdev);
			if (ret) {
				atomic64_inc(&sbi->io_errors);
				sbi->coverage_valid = false;
			}
		}
		mutex_unlock(&sbi->fs_lock);
		return ret;
	}

	case TRIB_IOC_GET_SNAPSHOT: {
		struct trib_epoch_snapshot *snap;
		u32 flags = 0;

		snap = kzalloc(sizeof(*snap), GFP_KERNEL);
		if (!snap)
			return -ENOMEM;

		mutex_lock(&sbi->fs_lock);
		snap->magic = TRIB_UAPI_MAGIC;
		snap->version = TRIB_UAPI_VERSION;
		snap->mode = sbi->mode;
		if (sbi->frozen)
			flags |= TRIB_FLAG_FROZEN;
		if (sbi->coverage_valid && !sbi->epoch_prewarmed && atomic64_read(&sbi->io_errors) == 0)
			flags |= TRIB_FLAG_COVERAGE_VALID;
		if (sbi->epoch_prewarmed)
			flags |= TRIB_FLAG_EPOCH_PREWARMED;
		if (sb_rdonly(sb))
			flags |= TRIB_FLAG_READONLY;
		if (sbi->test_io_error)
			flags |= TRIB_FLAG_TEST_IO_ERR;
		snap->flags = flags;
		snap->epoch_gen = sbi->epoch_gen;
		snap->io_errors = atomic64_read(&sbi->io_errors);
		snap->open_file_count = atomic_read(&sbi->open_file_count);
		snap->logical_reads = atomic64_read(&sbi->logical_reads);
		snap->logical_writes = atomic64_read(&sbi->logical_writes);
		snap->cache_page_hits = atomic64_read(&sbi->cache_page_hits);
		snap->cache_page_misses = atomic64_read(&sbi->cache_page_misses);
		snap->dcache_hits = atomic64_read(&sbi->dcache_hits);
		snap->dcache_neg_hits = atomic64_read(&sbi->dcache_neg_hits);
		snap->dcache_misses = atomic64_read(&sbi->dcache_misses);
		snap->bdev_reads = atomic64_read(&sbi->bdev_reads);
		snap->bdev_writes = atomic64_read(&sbi->bdev_writes);
		snap->unsupported_ops = atomic64_read(&sbi->unsupported_ops);
		snap->collisions = atomic64_read(&sbi->collisions);
		snap->deleted_count = sbi->delhist_count;
		strscpy(snap->epoch_id, sbi->epoch_id, sizeof(snap->epoch_id));
		memcpy(snap->read_bitmap, sbi->read_bmp, TRIB_BITMAP_BYTES);
		memcpy(snap->write_bitmap, sbi->write_bmp, TRIB_BITMAP_BYTES);
		mutex_unlock(&sbi->fs_lock);

		if (copy_to_user((void __user *)arg, snap, sizeof(*snap)))
			ret = -EFAULT;
		kfree(snap);
		return ret;
	}

	case TRIB_IOC_SEED_BITMAPS: {
		struct trib_bitmap_seed *seed;
		unsigned long *r_in, *w_in;

		seed = kzalloc(sizeof(*seed), GFP_KERNEL);
		if (!seed)
			return -ENOMEM;
		if (copy_from_user(seed, (void __user *)arg, sizeof(*seed))) {
			kfree(seed);
			return -EFAULT;
		}
		if (seed->magic != TRIB_UAPI_MAGIC || seed->version != TRIB_UAPI_VERSION) {
			kfree(seed);
			return -EINVAL;
		}
		r_in = (unsigned long *)seed->read_bitmap;
		w_in = (unsigned long *)seed->write_bitmap;
		mutex_lock(&sbi->fs_lock);
		/* Monotonic OR only — NEVER strips any bit! */
		bitmap_or(sbi->read_bmp, sbi->read_bmp, r_in, TRIB_TOTAL_BLOCKS);
		bitmap_or(sbi->write_bmp, sbi->write_bmp, w_in, TRIB_TOTAL_BLOCKS);
		if (seed->prior_epoch_gen >= sbi->epoch_gen)
			sbi->epoch_gen = seed->prior_epoch_gen + 1;
		mutex_unlock(&sbi->fs_lock);
		kfree(seed);
		return 0;
	}

	case TRIB_IOC_UNSAFE_RESET_EPOCH: {
		/* ONLY permitted on deliberately unsafe experimental prewarmed mounts! */
		if (!sbi->unsafe_allow_prewarm)
			return -EPERM;
		mutex_lock(&sbi->fs_lock);
		bitmap_zero(sbi->read_bmp, TRIB_TOTAL_BLOCKS);
		bitmap_zero(sbi->write_bmp, TRIB_TOTAL_BLOCKS);
		atomic64_set(&sbi->logical_reads, 0);
		atomic64_set(&sbi->logical_writes, 0);
		atomic64_set(&sbi->cache_page_hits, 0);
		atomic64_set(&sbi->cache_page_misses, 0);
		atomic64_set(&sbi->dcache_hits, 0);
		atomic64_set(&sbi->dcache_neg_hits, 0);
		atomic64_set(&sbi->dcache_misses, 0);
		atomic64_set(&sbi->bdev_reads, 0);
		atomic64_set(&sbi->bdev_writes, 0);
		sbi->epoch_prewarmed = true;
		sbi->coverage_valid = false;
		mutex_unlock(&sbi->fs_lock);
		return 0;
	}

	case TRIB_IOC_GET_DELHIST: {
		struct trib_delhist_buf *dbuf;

		dbuf = kzalloc(sizeof(*dbuf), GFP_KERNEL);
		if (!dbuf)
			return -ENOMEM;
		mutex_lock(&sbi->fs_lock);
		dbuf->magic = TRIB_UAPI_MAGIC;
		dbuf->count = sbi->delhist_count;
		memcpy(dbuf->entries, sbi->delhist, sizeof(dbuf->entries));
		mutex_unlock(&sbi->fs_lock);
		if (copy_to_user((void __user *)arg, dbuf, sizeof(*dbuf)))
			ret = -EFAULT;
		kfree(dbuf);
		return ret;
	}

	case TRIB_IOC_INJECT_IO_ERR: {
		if (!sbi->test_io_error)
			return -EPERM;
		atomic64_inc(&sbi->io_errors);
		sbi->coverage_valid = false;
		return 0;
	}

	default:
		return -ENOTTY;
	}
}

static const struct file_operations trib_dir_fops = {
	.open           = trib_dir_open,
	.llseek         = generic_file_llseek,
	.read           = generic_read_dir,
	.iterate_shared = trib_dir_iterate,
	.unlocked_ioctl = trib_dir_ioctl,
};

/* ---- Regular file inode operations (getattr, setattr) ---- */

static int trib_getattr(struct mnt_idmap *idmap, const struct path *path,
			struct kstat *stat, u32 request_mask, unsigned int query_flags)
{
	struct inode *inode = d_inode(path->dentry);
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	struct trib_inode_info *ti = TRIB_I(inode);

	if (!ti->is_dir) {
		trib_mark_read(sbi, trib_slot_meta_block(ti->slot));
		if (sbi->mode == TRIB_MODE_UNCACHED) {
			struct trib_slot_meta meta;
			int ret;

			mutex_lock(&sbi->fs_lock);
			ret = trib_load_slot_meta_locked(sbi, ti->slot, &meta, true);
			mutex_unlock(&sbi->fs_lock);
			if (ret)
				return ret;
			if (meta.state != TRIB_STATE_ACTIVE)
				return -ENOENT;
			inode->i_mode = S_IFREG | (meta.mode & 0777);
			inode->i_uid = make_kuid(&init_user_ns, meta.uid);
			inode->i_gid = make_kgid(&init_user_ns, meta.gid);
			i_size_write(inode, meta.payload_len);
		}
	}
	generic_fillattr(idmap, request_mask, inode, stat);
	return 0;
}

static int trib_setattr(struct mnt_idmap *idmap, struct dentry *dentry, struct iattr *attr)
{
	struct inode *inode = d_inode(dentry);
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	struct trib_inode_info *ti = TRIB_I(inode);
	unsigned int valid = attr->ia_valid;
	bool has_supported = (valid & (ATTR_SIZE | ATTR_MODE | ATTR_UID | ATTR_GID)) != 0;
	bool has_explicit_time = (valid & (ATTR_ATIME_SET | ATTR_MTIME_SET)) != 0 ||
				 ((valid & (ATTR_ATIME | ATTR_MTIME | ATTR_CTIME)) && !has_supported);
	int ret;

	if (sbi->frozen || sb_rdonly(inode->i_sb))
		return -EROFS;
	if (has_explicit_time) {
		atomic64_inc(&sbi->unsupported_ops);
		return -EOPNOTSUPP;
	}
	if ((valid & ATTR_MODE) && (attr->ia_mode & 07000)) {
		atomic64_inc(&sbi->unsupported_ops);
		return -EOPNOTSUPP;
	}
	if ((valid & ATTR_SIZE) && attr->ia_size > TRIB_MAX_PAYLOAD_BYTES)
		return -EFBIG;

	ret = setattr_prepare(idmap, dentry, attr);
	if (ret)
		return ret;

	mutex_lock(&sbi->fs_lock);
	if (sbi->frozen) {
		mutex_unlock(&sbi->fs_lock);
		return -EROFS;
	}

	/* Observe metadata block on setattr */
	trib_mark_read(sbi, trib_slot_meta_block(ti->slot));
	trib_mark_write(sbi, trib_slot_meta_block(ti->slot));

	if (valid & ATTR_MODE)
		inode->i_mode = S_IFREG | (attr->ia_mode & 0777);
	if (valid & ATTR_UID)
		inode->i_uid = attr->ia_uid;
	if (valid & ATTR_GID)
		inode->i_gid = attr->ia_gid;

	if (valid & ATTR_SIZE) {
		loff_t old_size = i_size_read(inode);
		loff_t new_size = attr->ia_size;
		u32 mblk = trib_slot_meta_block(ti->slot);
		u32 old_nb = trib_payload_blocks((u32)old_size);
		u32 new_nb = trib_payload_blocks((u32)new_size);
		u32 i;

		for (i = 0; i < max(old_nb, new_nb); i++)
			trib_mark_write(sbi, mblk + 1 + i);

		if (sbi->mode == TRIB_MODE_UNCACHED) {
			/* Load existing payload, resize/zero-fill, write back immediately */
			memset(sbi->payload_buf, 0, TRIB_MAX_PAYLOAD_BYTES);
			if (old_size > 0 && new_size > 0) {
				for (i = 0; i < old_nb; i++) {
					trib_mark_read(sbi, mblk + 1 + i);
					ret = trib_read_raw_block(sbi, mblk + 1 + i, sbi->payload_buf + i * TRIB_BLOCK_SIZE);
					if (ret) {
						mutex_unlock(&sbi->fs_lock);
						return ret;
					}
				}
			}
			i_size_write(inode, new_size);
			ti->slot_gen++;
			ret = trib_uncached_write_slot_locked(sbi, inode, sbi->payload_buf, (u32)new_size);
			if (ret) {
				mutex_unlock(&sbi->fs_lock);
				return ret;
			}
		} else {
			if (new_size < old_size) {
				truncate_setsize(inode, new_size);
				if (new_nb > 0) {
					struct folio *f = read_mapping_folio(inode->i_mapping, new_nb - 1, NULL);

					if (!IS_ERR(f)) {
						folio_lock(f);
						folio_mark_dirty(f);
						folio_unlock(f);
						folio_put(f);
					}
				}
			} else if (new_size > old_size) {
				/* Ensure all existing pages are resident & zero-extend */
				for (i = 0; i < old_nb; i++) {
					struct folio *f = read_mapping_folio(inode->i_mapping, i, NULL);

					if (IS_ERR(f)) {
						mutex_unlock(&sbi->fs_lock);
						return PTR_ERR(f);
					}
					if (i == old_nb - 1 && (old_size % TRIB_BLOCK_SIZE) != 0) {
						folio_lock(f);
						folio_zero_segment(f, old_size % TRIB_BLOCK_SIZE, TRIB_BLOCK_SIZE);
						folio_mark_dirty(f);
						folio_unlock(f);
					}
					folio_put(f);
				}
				for (i = old_nb; i < new_nb; i++) {
					struct folio *f = filemap_grab_folio(inode->i_mapping, i);

					if (IS_ERR(f)) {
						mutex_unlock(&sbi->fs_lock);
						return PTR_ERR(f);
					}
					folio_zero_range(f, 0, TRIB_BLOCK_SIZE);
					folio_mark_uptodate(f);
					folio_mark_dirty(f);
					folio_unlock(f);
					folio_put(f);
				}
				i_size_write(inode, new_size);
			}
			ti->slot_gen++;
			ti->dirty = true;
			sbi->slot_cache[ti->slot].mode = inode->i_mode & 0777;
			sbi->slot_cache[ti->slot].uid = from_kuid(&init_user_ns, inode->i_uid);
			sbi->slot_cache[ti->slot].gid = from_kgid(&init_user_ns, inode->i_gid);
			sbi->slot_cache[ti->slot].payload_len = (u32)new_size;
			sbi->slot_cache[ti->slot].generation = ti->slot_gen;
			mark_inode_dirty(inode);
		}
	} else if (has_supported) {
		/* chmod / chown only */
		ti->slot_gen++;
		if (sbi->mode == TRIB_MODE_UNCACHED) {
			struct trib_slot_meta meta;

			ret = trib_load_slot_meta_locked(sbi, ti->slot, &meta, true);
			if (ret) {
				mutex_unlock(&sbi->fs_lock);
				return ret;
			}
			meta.mode = inode->i_mode & 0777;
			meta.uid = from_kuid(&init_user_ns, inode->i_uid);
			meta.gid = from_kgid(&init_user_ns, inode->i_gid);
			meta.generation = ti->slot_gen;
			ret = trib_encode_slot_meta(sbi, &meta, sbi->io_block_buf);
			if (!ret)
				ret = trib_write_raw_block(sbi, trib_slot_meta_block(ti->slot), sbi->io_block_buf);
			if (ret) {
				mutex_unlock(&sbi->fs_lock);
				return ret;
			}
		} else {
			ti->dirty = true;
			sbi->slot_cache[ti->slot].mode = inode->i_mode & 0777;
			sbi->slot_cache[ti->slot].uid = from_kuid(&init_user_ns, inode->i_uid);
			sbi->slot_cache[ti->slot].gid = from_kgid(&init_user_ns, inode->i_gid);
			sbi->slot_cache[ti->slot].generation = ti->slot_gen;
			mark_inode_dirty(inode);
		}
	}

	atomic64_inc(&sbi->logical_writes);
	mutex_unlock(&sbi->fs_lock);
	return 0;
}

static const struct inode_operations trib_file_iops = {
	.getattr = trib_getattr,
	.setattr = trib_setattr,
};

/* ---- Address space operations (Linux kernel page cache for mode=cached) ---- */

static int trib_read_folio(struct file *file, struct folio *folio)
{
	struct inode *inode = folio->mapping->host;
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	struct trib_inode_info *ti = TRIB_I(inode);
	pgoff_t idx = (pgoff_t)(folio_pos(folio) >> PAGE_SHIFT);
	loff_t isize = i_size_read(inode);
	u32 mblk = trib_slot_meta_block(ti->slot);
	int ret = 0;

	atomic64_inc(&sbi->cache_page_misses);

	if (idx >= TRIB_PAYLOAD_BLOCKS || (loff_t)(idx * TRIB_BLOCK_SIZE) >= isize) {
		folio_zero_range(folio, 0, folio_size(folio));
		folio_mark_uptodate(folio);
		folio_unlock(folio);
		return 0;
	}

	/* Read directly from bdev into folio page (ZERO fs_lock needed -> deadlock-free!) */
	ret = trib_bio_rw_page(sbi, mblk + 1 + (u32)idx, folio_page(folio, 0), false);
	if (ret) {
		folio_unlock(folio);
		return ret;
	}
	if ((loff_t)((idx + 1) * TRIB_BLOCK_SIZE) > isize) {
		size_t valid_len = (size_t)(isize - (loff_t)(idx * TRIB_BLOCK_SIZE));

		folio_zero_segment(folio, valid_len, TRIB_BLOCK_SIZE);
	}
	folio_mark_uptodate(folio);
	folio_unlock(folio);
	return 0;
}

static int trib_writepages(struct address_space *mapping, struct writeback_control *wbc)
{
	struct inode *inode = mapping->host;
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	int ret;

	mutex_lock(&sbi->fs_lock);
	ret = trib_commit_inode_locked(inode);
	mutex_unlock(&sbi->fs_lock);
	return ret;
}

static const struct address_space_operations trib_aops = {
	.read_folio  = trib_read_folio,
	.writepages  = trib_writepages,
	.dirty_folio = filemap_dirty_folio,
};

/* ---- Common open/release & enforceable rejections on regular files ---- */

static int trib_file_open(struct inode *inode, struct file *file)
{
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	struct trib_inode_info *ti = TRIB_I(inode);

	if (file->f_flags & O_DIRECT) {
		atomic64_inc(&sbi->unsupported_ops);
		return -EINVAL;
	}
	if ((file->f_mode & FMODE_WRITE) && (sbi->frozen || sb_rdonly(inode->i_sb)))
		return -EROFS;

	/* Record metadata block observation on open */
	trib_mark_read(sbi, trib_slot_meta_block(ti->slot));
	atomic_inc(&ti->open_count);
	atomic_inc(&sbi->open_file_count);
	return 0;
}

static int trib_file_release(struct inode *inode, struct file *file)
{
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	struct trib_inode_info *ti = TRIB_I(inode);

	atomic_dec(&ti->open_count);
	atomic_dec(&sbi->open_file_count);
	return 0;
}

static int trib_file_fsync(struct file *file, loff_t start, loff_t end, int datasync)
{
	struct inode *inode = file_inode(file);
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	int ret = 0;

	if (sb_rdonly(inode->i_sb))
		return 0;

	mutex_lock(&sbi->fs_lock);
	if (sbi->mode == TRIB_MODE_CACHED)
		ret = trib_commit_inode_locked(inode);
	if (!ret) {
		ret = blkdev_issue_flush(inode->i_sb->s_bdev);
		if (ret) {
			atomic64_inc(&sbi->io_errors);
			sbi->coverage_valid = false;
		}
	}
	mutex_unlock(&sbi->fs_lock);
	return ret;
}

static int trib_reject_mmap(struct file *file, struct vm_area_struct *vma)
{
	atomic64_inc(&TRIB_SB(file_inode(file)->i_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

/* M12 RO-only private mmap: strictly refused on ANY writable mount, uncached mount,
 * non-strict mount, or shared mapping. Permitted ONLY for private read/COW mappings
 * (e.g. ELF execve) on verified immutable read-only consumer mounts. */
static int trib_cached_mmap(struct file *file, struct vm_area_struct *vma)
{
	struct inode *inode = file_inode(file);
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	struct trib_inode_info *ti = TRIB_I(inode);
	u32 mblk = trib_slot_meta_block(ti->slot);
	u32 nblocks = trib_payload_blocks((u32)i_size_read(inode));
	u32 i;

	if (!sb_rdonly(inode->i_sb) ||
	    sbi->mode != TRIB_MODE_CACHED ||
	    !sbi->validate_strict ||
	    (vma->vm_flags & (VM_SHARED | VM_MAYSHARE))) {
		atomic64_inc(&sbi->unsupported_ops);
		return -EOPNOTSUPP;
	}

	trib_mark_read(sbi, mblk);
	for (i = 0; i < nblocks; i++)
		trib_mark_read(sbi, mblk + 1 + i);
	atomic64_inc(&sbi->logical_reads);

	return generic_file_readonly_mmap(file, vma);
}

static int trib_reject_lock(struct file *file, int cmd, struct file_lock *fl)
{
	atomic64_inc(&TRIB_SB(file_inode(file)->i_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

static int trib_reject_flock(struct file *file, int cmd, struct file_lock *fl)
{
	atomic64_inc(&TRIB_SB(file_inode(file)->i_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

static ssize_t trib_reject_splice_read(struct file *in, loff_t *ppos,
				       struct pipe_inode_info *pipe, size_t len, unsigned int flags)
{
	atomic64_inc(&TRIB_SB(file_inode(in)->i_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

static ssize_t trib_reject_splice_write(struct pipe_inode_info *pipe, struct file *out,
					loff_t *ppos, size_t len, unsigned int flags)
{
	atomic64_inc(&TRIB_SB(file_inode(out)->i_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

static ssize_t trib_reject_copy_file_range(struct file *in, loff_t pos_in,
					   struct file *out, loff_t pos_out,
					   size_t len, unsigned int flags)
{
	atomic64_inc(&TRIB_SB(file_inode(in)->i_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

static loff_t trib_reject_remap_file_range(struct file *in, loff_t pos_in,
					   struct file *out, loff_t pos_out,
					   loff_t len, unsigned int remap_flags)
{
	atomic64_inc(&TRIB_SB(file_inode(in)->i_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

static long trib_reject_fallocate(struct file *file, int mode, loff_t offset, loff_t len)
{
	atomic64_inc(&TRIB_SB(file_inode(file)->i_sb)->unsupported_ops);
	return -EOPNOTSUPP;
}

/* ---- Mode 1: Explicitly uncached direct-BIO read_iter / write_iter ---- */

static ssize_t trib_uncached_read_iter(struct kiocb *iocb, struct iov_iter *to)
{
	struct inode *inode = file_inode(iocb->ki_filp);
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	struct trib_inode_info *ti = TRIB_I(inode);
	struct trib_slot_meta meta;
	u32 mblk = trib_slot_meta_block(ti->slot);
	u32 nblocks, i;
	u8 calc_sha[32];
	loff_t pos = iocb->ki_pos;
	size_t count = iov_iter_count(to);
	size_t to_copy, copied;
	int ret;

	if (!is_sync_kiocb(iocb)) {
		atomic64_inc(&sbi->unsupported_ops);
		return -EOPNOTSUPP;
	}

	atomic64_inc(&sbi->logical_reads);
	mutex_lock(&sbi->fs_lock);
	ret = trib_load_slot_meta_locked(sbi, ti->slot, &meta, true);
	if (ret) {
		mutex_unlock(&sbi->fs_lock);
		return ret;
	}
	if (meta.state != TRIB_STATE_ACTIVE) {
		mutex_unlock(&sbi->fs_lock);
		return -ENOENT;
	}

	nblocks = trib_payload_blocks(meta.payload_len);
	/* Always mark metadata & payload blocks read (covers short reads & EOF too!) */
	for (i = 0; i < nblocks; i++) {
		trib_mark_read(sbi, mblk + 1 + i);
		ret = trib_read_raw_block(sbi, mblk + 1 + i, sbi->payload_buf + i * TRIB_BLOCK_SIZE);
		if (ret) {
			mutex_unlock(&sbi->fs_lock);
			return ret;
		}
	}
	ret = trib_sha256(sbi, sbi->payload_buf, meta.payload_len, calc_sha);
	if (ret || memcmp(calc_sha, meta.payload_sha256, 32) != 0) {
		atomic64_inc(&sbi->io_errors);
		sbi->coverage_valid = false;
		mutex_unlock(&sbi->fs_lock);
		return -EIO;
	}

	if (pos >= meta.payload_len || count == 0) {
		mutex_unlock(&sbi->fs_lock);
		return 0;
	}
	to_copy = min_t(size_t, count, (size_t)(meta.payload_len - pos));
	copied = copy_to_iter(sbi->payload_buf + pos, to_copy, to);
	iocb->ki_pos = pos + copied;
	mutex_unlock(&sbi->fs_lock);
	return copied;
}

static ssize_t trib_uncached_write_iter(struct kiocb *iocb, struct iov_iter *from)
{
	struct inode *inode = file_inode(iocb->ki_filp);
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	struct trib_inode_info *ti = TRIB_I(inode);
	struct trib_slot_meta meta;
	u32 mblk = trib_slot_meta_block(ti->slot);
	u32 old_len, old_blocks, new_len, i;
	loff_t pos;
	size_t count = iov_iter_count(from);
	int ret;

	if (!is_sync_kiocb(iocb)) {
		atomic64_inc(&sbi->unsupported_ops);
		return -EOPNOTSUPP;
	}
	if (sbi->frozen || sb_rdonly(inode->i_sb))
		return -EROFS;

	inode_lock(inode);
	mutex_lock(&sbi->fs_lock);
	if (sbi->frozen) {
		ret = -EROFS;
		goto out;
	}
	ret = trib_load_slot_meta_locked(sbi, ti->slot, &meta, true);
	if (ret)
		goto out;
	if (meta.state != TRIB_STATE_ACTIVE) {
		ret = -ENOENT;
		goto out;
	}

	old_len = meta.payload_len;
	pos = (iocb->ki_flags & IOCB_APPEND) ? old_len : iocb->ki_pos;
	if (pos < 0 || pos + count > TRIB_MAX_PAYLOAD_BYTES) {
		ret = -EFBIG;
		goto out;
	}
	if (count == 0) {
		ret = 0;
		goto out;
	}

	memset(sbi->payload_buf, 0, TRIB_MAX_PAYLOAD_BYTES);
	old_blocks = trib_payload_blocks(old_len);
	for (i = 0; i < old_blocks; i++) {
		trib_mark_read(sbi, mblk + 1 + i);
		ret = trib_read_raw_block(sbi, mblk + 1 + i, sbi->payload_buf + i * TRIB_BLOCK_SIZE);
		if (ret)
			goto out;
	}
	if (copy_from_iter(sbi->payload_buf + pos, count, from) != count) {
		ret = -EFAULT;
		goto out;
	}

	new_len = max_t(u32, old_len, (u32)(pos + count));
	i_size_write(inode, new_len);
	ti->slot_gen = max(ti->slot_gen, meta.generation) + 1;
	ret = trib_uncached_write_slot_locked(sbi, inode, sbi->payload_buf, new_len);
	if (ret)
		goto out;

	iocb->ki_pos = pos + count;
	atomic64_inc(&sbi->logical_writes);
	ret = (int)count;
out:
	mutex_unlock(&sbi->fs_lock);
	inode_unlock(inode);
	return ret;
}

static const struct file_operations trib_uncached_fops = {
	.llseek           = generic_file_llseek,
	.open             = trib_file_open,
	.release          = trib_file_release,
	.read_iter        = trib_uncached_read_iter,
	.write_iter       = trib_uncached_write_iter,
	.fsync            = trib_file_fsync,
	.mmap             = trib_reject_mmap,
	.lock             = trib_reject_lock,
	.flock            = trib_reject_flock,
	.splice_read      = trib_reject_splice_read,
	.splice_write     = trib_reject_splice_write,
	.copy_file_range  = trib_reject_copy_file_range,
	.remap_file_range = trib_reject_remap_file_range,
	.fallocate        = trib_reject_fallocate,
};

/* ---- Mode 2: Linux kernel page-cache read_iter / write_iter with full logical tracking ---- */

static ssize_t trib_cached_read_iter(struct kiocb *iocb, struct iov_iter *to)
{
	struct inode *inode = file_inode(iocb->ki_filp);
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	struct trib_inode_info *ti = TRIB_I(inode);
	u32 mblk = trib_slot_meta_block(ti->slot);
	u32 nblocks = trib_payload_blocks((u32)i_size_read(inode));
	u32 i;
	s64 misses_before;
	ssize_t ret;

	if (!is_sync_kiocb(iocb)) {
		atomic64_inc(&sbi->unsupported_ops);
		return -EOPNOTSUPP;
	}

	/* Record logical read dependencies BEFORE page-cache lookup (covers warm hits, short reads & EOF!) */
	trib_mark_read(sbi, mblk);
	for (i = 0; i < nblocks; i++)
		trib_mark_read(sbi, mblk + 1 + i);
	atomic64_inc(&sbi->logical_reads);

	misses_before = atomic64_read(&sbi->cache_page_misses);
	ret = generic_file_read_iter(iocb, to);
	if (ret > 0 && atomic64_read(&sbi->cache_page_misses) == misses_before)
		atomic64_inc(&sbi->cache_page_hits);
	return ret;
}

static ssize_t trib_cached_write_iter(struct kiocb *iocb, struct iov_iter *from)
{
	struct inode *inode = file_inode(iocb->ki_filp);
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	struct trib_inode_info *ti = TRIB_I(inode);
	struct address_space *mapping = inode->i_mapping;
	u32 mblk = trib_slot_meta_block(ti->slot);
	loff_t old_size, pos, end;
	size_t count = iov_iter_count(from);
	u32 first_blk, last_blk, old_nb, i;
	ssize_t written = 0;
	int ret = 0;

	if (!is_sync_kiocb(iocb)) {
		atomic64_inc(&sbi->unsupported_ops);
		return -EOPNOTSUPP;
	}
	if (sbi->frozen || sb_rdonly(inode->i_sb))
		return -EROFS;

	inode_lock(inode);
	mutex_lock(&sbi->fs_lock);
	if (sbi->frozen) {
		ret = -EROFS;
		goto out;
	}

	old_size = i_size_read(inode);
	pos = (iocb->ki_flags & IOCB_APPEND) ? old_size : iocb->ki_pos;
	if (pos < 0 || pos + count > TRIB_MAX_PAYLOAD_BYTES) {
		ret = -EFBIG;
		goto out;
	}
	if (count == 0) {
		ret = 0;
		goto out;
	}

	end = pos + count;
	old_nb = trib_payload_blocks((u32)old_size);
	first_blk = (u32)(pos / TRIB_BLOCK_SIZE);
	last_blk = (u32)((end - 1) / TRIB_BLOCK_SIZE);

	/* Mark cumulative logical read/write bitmaps immediately (preserves reverted writes!) */
	trib_mark_read(sbi, mblk);
	trib_mark_write(sbi, mblk);
	for (i = first_blk; i <= last_blk; i++)
		trib_mark_write(sbi, mblk + 1 + i);
	if (pos > old_size) {
		/* Zero-filled hole spans between old_size and pos */
		u32 hole_start = old_nb ? (old_nb - 1) : 0;

		for (i = hole_start; i <= first_blk; i++)
			trib_mark_write(sbi, mblk + 1 + i);
	}

	/* Ensure existing pages that survive untouched or partially overwritten are resident in cache */
	if (pos > old_size && old_nb > 0 && (old_size % TRIB_BLOCK_SIZE) != 0) {
		struct folio *f = read_mapping_folio(mapping, old_nb - 1, NULL);

		if (IS_ERR(f)) {
			ret = PTR_ERR(f);
			goto out;
		}
		folio_lock(f);
		folio_zero_segment(f, old_size % TRIB_BLOCK_SIZE, TRIB_BLOCK_SIZE);
		folio_mark_dirty(f);
		folio_unlock(f);
		folio_put(f);
	}
	for (i = old_nb; i < first_blk; i++) {
		struct folio *f = filemap_grab_folio(mapping, i);

		if (IS_ERR(f)) {
			ret = PTR_ERR(f);
			goto out;
		}
		folio_zero_range(f, 0, TRIB_BLOCK_SIZE);
		folio_mark_uptodate(f);
		folio_mark_dirty(f);
		folio_unlock(f);
		folio_put(f);
	}

	while (written < (ssize_t)count) {
		loff_t cur = pos + written;
		pgoff_t idx = (pgoff_t)(cur / TRIB_BLOCK_SIZE);
		size_t off = (size_t)(cur % TRIB_BLOCK_SIZE);
		size_t chunk = min_t(size_t, count - written, TRIB_BLOCK_SIZE - off);
		struct folio *folio;
		void *kaddr;

		if (idx < old_nb && chunk < TRIB_BLOCK_SIZE) {
			trib_mark_read(sbi, mblk + 1 + (u32)idx);
			folio = read_mapping_folio(mapping, idx, NULL);
			if (IS_ERR(folio)) {
				ret = PTR_ERR(folio);
				goto out;
			}
			folio_lock(folio);
		} else {
			folio = filemap_grab_folio(mapping, idx);
			if (IS_ERR(folio)) {
				ret = PTR_ERR(folio);
				goto out;
			}
			if (!folio_test_uptodate(folio) && chunk < TRIB_BLOCK_SIZE)
				folio_zero_range(folio, 0, TRIB_BLOCK_SIZE);
		}

		kaddr = kmap_local_folio(folio, 0);
		if (copy_from_iter(kaddr + off, chunk, from) != chunk) {
			kunmap_local(kaddr);
			folio_unlock(folio);
			folio_put(folio);
			ret = -EFAULT;
			goto out;
		}
		kunmap_local(kaddr);
		folio_mark_uptodate(folio);
		folio_mark_dirty(folio);
		folio_unlock(folio);
		folio_put(folio);
		written += chunk;
	}

	if (end > old_size)
		i_size_write(inode, end);
	ti->slot_gen++;
	ti->dirty = true;
	sbi->slot_cache[ti->slot].payload_len = (u32)i_size_read(inode);
	sbi->slot_cache[ti->slot].generation = ti->slot_gen;
	mark_inode_dirty(inode);

	iocb->ki_pos = pos + written;
	atomic64_inc(&sbi->logical_writes);
	ret = (int)written;
out:
	mutex_unlock(&sbi->fs_lock);
	inode_unlock(inode);
	return ret;
}

static const struct file_operations trib_cached_fops = {
	.llseek           = generic_file_llseek,
	.open             = trib_file_open,
	.release          = trib_file_release,
	.read_iter        = trib_cached_read_iter,
	.write_iter       = trib_cached_write_iter,
	.fsync            = trib_file_fsync,
	.mmap             = trib_cached_mmap,
	.lock             = trib_reject_lock,
	.flock            = trib_reject_flock,
	.splice_read      = trib_reject_splice_read,
	.splice_write     = trib_reject_splice_write,
	.copy_file_range  = trib_reject_copy_file_range,
	.remap_file_range = trib_reject_remap_file_range,
	.fallocate        = trib_reject_fallocate,
};

/* ---- Superblock operations ---- */

static struct inode *trib_alloc_inode(struct super_block *sb)
{
	struct trib_inode_info *ti;

	ti = alloc_inode_sb(sb, trib_inode_cachep, GFP_KERNEL);
	if (!ti)
		return NULL;
	ti->is_dir = false;
	ti->dir_idx = 0;
	ti->slot = 0;
	ti->slot_gen = 0;
	ti->disk_nblocks = 0;
	ti->path_len = 0;
	ti->path[0] = '\0';
	ti->dirty = false;
	atomic_set(&ti->open_count, 0);
	return &ti->vfs_inode;
}

static void trib_free_inode(struct inode *inode)
{
	kmem_cache_free(trib_inode_cachep, TRIB_I(inode));
}

static int trib_write_inode(struct inode *inode, struct writeback_control *wbc)
{
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	int ret;

	if (TRIB_I(inode)->is_dir || !TRIB_I(inode)->dirty)
		return 0;
	mutex_lock(&sbi->fs_lock);
	ret = trib_commit_inode_locked(inode);
	mutex_unlock(&sbi->fs_lock);
	return ret;
}

static void trib_evict_inode(struct inode *inode)
{
	struct trib_sb_info *sbi = TRIB_SB(inode->i_sb);
	struct trib_inode_info *ti = TRIB_I(inode);

	if (!ti->is_dir && ti->dirty && inode->i_nlink > 0 && !sb_rdonly(inode->i_sb)) {
		mutex_lock(&sbi->fs_lock);
		trib_commit_inode_locked(inode);
		mutex_unlock(&sbi->fs_lock);
	}
	truncate_inode_pages_final(&inode->i_data);
	clear_inode(inode);
}

static int trib_sync_fs(struct super_block *sb, int wait)
{
	struct trib_sb_info *sbi = TRIB_SB(sb);

	if (sb_rdonly(sb))
		return 0;
	if (wait) {
		int ret = blkdev_issue_flush(sb->s_bdev);

		if (ret) {
			atomic64_inc(&sbi->io_errors);
			sbi->coverage_valid = false;
		}
		return ret;
	}
	return 0;
}

static int trib_statfs(struct dentry *dentry, struct kstatfs *buf)
{
	buf->f_type = TRIB_FS_MAGIC;
	buf->f_bsize = TRIB_BLOCK_SIZE;
	buf->f_blocks = TRIB_TOTAL_BLOCKS;
	buf->f_bfree = TRIB_TOTAL_BLOCKS;
	buf->f_bavail = TRIB_TOTAL_BLOCKS;
	buf->f_files = TRIB_SLOT_COUNT;
	buf->f_ffree = TRIB_SLOT_COUNT;
	buf->f_namelen = TRIB_MAX_NAME_BYTES;
	return 0;
}

static int trib_show_options(struct seq_file *m, struct dentry *root)
{
	struct trib_sb_info *sbi = TRIB_SB(root->d_sb);

	seq_printf(m, ",mode=%s", sbi->mode == TRIB_MODE_CACHED ? "cached" : "uncached");
	seq_printf(m, ",validate=%s", sbi->validate_strict ? "strict" : "header");
	if (sbi->epoch_id[0])
		seq_printf(m, ",epoch_id=%s", sbi->epoch_id);
	if (sbi->unsafe_allow_prewarm)
		seq_puts(m, ",unsafe_allow_prewarm=1");
	seq_printf(m, ",build_id=%s", TRIB_BUILD_ID);
	return 0;
}

static void trib_put_super(struct super_block *sb)
{
	struct trib_sb_info *sbi = TRIB_SB(sb);

	if (!sbi)
		return;
	if (sbi->sha_tfm)
		crypto_free_shash(sbi->sha_tfm);
	kvfree(sbi->slot_cache);
	kvfree(sbi->slot_loaded);
	kvfree(sbi->io_block_buf);
	kvfree(sbi->payload_buf);
	kfree(sbi);
	sb->s_fs_info = NULL;
}

static const struct super_operations trib_sops = {
	.alloc_inode  = trib_alloc_inode,
	.free_inode   = trib_free_inode,
	.write_inode  = trib_write_inode,
	.evict_inode  = trib_evict_inode,
	.sync_fs      = trib_sync_fs,
	.statfs       = trib_statfs,
	.show_options = trib_show_options,
	.put_super    = trib_put_super,
};

/* ---- Mount / fs_context parsing ---- */

enum {
	Opt_mode,
	Opt_dirs,
	Opt_epoch_id,
	Opt_validate,
	Opt_unsafe_prewarm,
	Opt_test_io_err,
};

static const struct fs_parameter_spec trib_fs_params[] = {
	fsparam_string("mode", Opt_mode),
	fsparam_string("dirs", Opt_dirs),
	fsparam_string("epoch_id", Opt_epoch_id),
	fsparam_string("validate", Opt_validate),
	fsparam_u32("unsafe_allow_prewarm", Opt_unsafe_prewarm),
	fsparam_u32("test_io_error", Opt_test_io_err),
	{}
};

static int trib_parse_param(struct fs_context *fc, struct fs_parameter *param)
{
	struct trib_mount_opts *opts = fc->fs_private;
	struct fs_parse_result result;
	int opt;

	opt = fs_parse(fc, trib_fs_params, param, &result);
	if (opt < 0)
		return opt;

	switch (opt) {
	case Opt_mode:
		if (strcmp(param->string, "uncached") == 0)
			opts->mode = TRIB_MODE_UNCACHED;
		else if (strcmp(param->string, "cached") == 0)
			opts->mode = TRIB_MODE_CACHED;
		else
			return -EINVAL;
		break;
	case Opt_dirs:
		kfree(opts->dirs_raw);
		opts->dirs_raw = kstrdup(param->string, GFP_KERNEL);
		if (!opts->dirs_raw)
			return -ENOMEM;
		break;
	case Opt_epoch_id:
		strscpy(opts->epoch_id, param->string, sizeof(opts->epoch_id));
		break;
	case Opt_validate:
		if (strcmp(param->string, "strict") == 0)
			opts->validate_strict = true;
		else if (strcmp(param->string, "header") == 0)
			opts->validate_strict = false;
		else
			return -EINVAL;
		break;
	case Opt_unsafe_prewarm:
		opts->unsafe_allow_prewarm = (result.uint_32 != 0);
		break;
	case Opt_test_io_err:
		opts->test_io_error = (result.uint_32 != 0);
		break;
	default:
		return -EINVAL;
	}
	return 0;
}

static int trib_fill_super(struct super_block *sb, struct fs_context *fc)
{
	struct trib_mount_opts *opts = fc->fs_private;
	struct trib_sb_info *sbi;
	struct inode *root_inode;
	u64 dev_bytes;
	int ret;

	dev_bytes = bdev_nr_bytes(sb->s_bdev);
	if (dev_bytes != TRIB_IMAGE_SIZE) {
		pr_err("invalid device size %llu (expected %llu)\n", dev_bytes, TRIB_IMAGE_SIZE);
		return -EINVAL;
	}
	if (!sb_set_blocksize(sb, TRIB_BLOCK_SIZE)) {
		pr_err("failed to set blocksize %u\n", TRIB_BLOCK_SIZE);
		return -EINVAL;
	}

	sbi = kzalloc(sizeof(*sbi), GFP_KERNEL);
	if (!sbi)
		return -ENOMEM;
	sbi->sb = sb;
	mutex_init(&sbi->fs_lock);
	sbi->mode = opts->mode;
	sbi->validate_strict = opts->validate_strict;
	sbi->unsafe_allow_prewarm = opts->unsafe_allow_prewarm;
	sbi->test_io_error = opts->test_io_error;
	sbi->coverage_valid = true;
	sbi->epoch_prewarmed = false;
	sbi->epoch_gen = 1;
	strscpy(sbi->epoch_id, opts->epoch_id[0] ? opts->epoch_id : "default", sizeof(sbi->epoch_id));
	atomic64_set(&sbi->next_file_ino, TRIB_FILE_INO_BASE);

	sbi->sha_tfm = crypto_alloc_shash("sha256", 0, 0);
	if (IS_ERR(sbi->sha_tfm)) {
		ret = PTR_ERR(sbi->sha_tfm);
		sbi->sha_tfm = NULL;
		goto err_free;
	}

	sbi->slot_cache = kvcalloc(TRIB_SLOT_COUNT, sizeof(*sbi->slot_cache), GFP_KERNEL);
	sbi->slot_loaded = kvcalloc(TRIB_SLOT_COUNT, sizeof(*sbi->slot_loaded), GFP_KERNEL);
	sbi->io_block_buf = kvzalloc(TRIB_BLOCK_SIZE, GFP_KERNEL);
	sbi->payload_buf = kvzalloc(TRIB_MAX_PAYLOAD_BYTES, GFP_KERNEL);
	if (!sbi->slot_cache || !sbi->slot_loaded || !sbi->io_block_buf || !sbi->payload_buf) {
		ret = -ENOMEM;
		goto err_free;
	}

	ret = trib_parse_declared_dirs(sbi, opts->dirs_raw);
	if (ret) {
		pr_err("invalid declared dirs option: %d\n", ret);
		goto err_free;
	}

	sb->s_fs_info = sbi;
	sb->s_magic = TRIB_FS_MAGIC;
	sb->s_op = &trib_sops;
	set_default_d_op(sb, &trib_dops);
	sb->s_maxbytes = TRIB_MAX_PAYLOAD_BYTES;
	sb->s_time_gran = 1;

	/* Validate immutable header (blocks 0..15) ALWAYS */
	ret = trib_validate_header_on_mount(sbi);
	if (ret)
		goto err_free;

	/* Strict validation checks all 1,023 slots, digests, zero tails & declared dirs */
	if (sbi->validate_strict) {
		ret = trib_validate_all_slots_on_mount(sbi);
		if (ret)
			goto err_free;
	}

	/* Reset telemetry counters & invalidate bdev page cache so epoch starts genuinely cold! */
	atomic64_set(&sbi->bdev_reads, 0);
	atomic64_set(&sbi->bdev_writes, 0);
	bitmap_zero(sbi->read_bmp, TRIB_TOTAL_BLOCKS);
	bitmap_zero(sbi->write_bmp, TRIB_TOTAL_BLOCKS);
	invalidate_bdev(sb->s_bdev);

	root_inode = trib_get_dir_inode(sb, 0);
	if (IS_ERR(root_inode)) {
		ret = PTR_ERR(root_inode);
		goto err_free;
	}
	sb->s_root = d_make_root(root_inode);
	if (!sb->s_root) {
		ret = -ENOMEM;
		goto err_free;
	}
	return 0;

err_free:
	trib_put_super(sb);
	return ret;
}

static int trib_get_tree(struct fs_context *fc)
{
	return get_tree_bdev(fc, trib_fill_super);
}

static void trib_free_fc(struct fs_context *fc)
{
	struct trib_mount_opts *opts = fc->fs_private;

	if (opts) {
		kfree(opts->dirs_raw);
		kfree(opts);
	}
}

static const struct fs_context_operations trib_ctx_ops = {
	.parse_param = trib_parse_param,
	.get_tree    = trib_get_tree,
	.free        = trib_free_fc,
};

static int trib_init_fs_context(struct fs_context *fc)
{
	struct trib_mount_opts *opts = kzalloc(sizeof(*opts), GFP_KERNEL);

	if (!opts)
		return -ENOMEM;
	opts->mode = TRIB_MODE_UNCACHED;
	opts->validate_strict = true;
	fc->fs_private = opts;
	fc->ops = &trib_ctx_ops;
	return 0;
}

static struct file_system_type trib_fs_type = {
	.owner           = THIS_MODULE,
	.name            = "tributary_stable",
	.fs_flags        = FS_REQUIRES_DEV,
	.init_fs_context = trib_init_fs_context,
	.parameters      = trib_fs_params,
	.kill_sb         = kill_block_super,
};

static void trib_inode_init_once(void *obj)
{
	struct trib_inode_info *ti = obj;

	inode_init_once(&ti->vfs_inode);
}

static int __init trib_init(void)
{
	int ret;

	trib_inode_cachep = kmem_cache_create("tributary_stable_inode_cache",
					      sizeof(struct trib_inode_info), 0,
					      SLAB_RECLAIM_ACCOUNT | SLAB_ACCOUNT,
					      trib_inode_init_once);
	if (!trib_inode_cachep)
		return -ENOMEM;

	ret = register_filesystem(&trib_fs_type);
	if (ret) {
		kmem_cache_destroy(trib_inode_cachep);
		pr_err("register_filesystem failed: %d\n", ret);
		return ret;
	}
	pr_info("loaded native v1 stable-slot filesystem (64 MiB, 1023 slots)\n");
	return 0;
}

static void __exit trib_exit(void)
{
	unregister_filesystem(&trib_fs_type);
	rcu_barrier();
	kmem_cache_destroy(trib_inode_cachep);
	pr_info("unloaded\n");
}

module_init(trib_init);
module_exit(trib_exit);

MODULE_LICENSE("GPL");
MODULE_AUTHOR("Tributary M11");
MODULE_DESCRIPTION("Tributary Disk v1 native stable-slot block filesystem with logical dependency tracking");
MODULE_VERSION("1.1.0-m12");

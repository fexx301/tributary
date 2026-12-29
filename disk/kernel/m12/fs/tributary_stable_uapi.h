/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef _TRIBUTARY_STABLE_UAPI_H
#define _TRIBUTARY_STABLE_UAPI_H

#ifdef __KERNEL__
#include <linux/ioctl.h>
#include <linux/types.h>
#else
#include <stdint.h>
#include <sys/ioctl.h>
typedef uint8_t  __u8;
typedef uint16_t __u16;
typedef uint32_t __u32;
typedef uint64_t __u64;
#endif

#define TRIB_UAPI_MAGIC      0x5452534eU /* "TRSN" */
#define TRIB_UAPI_VERSION    1U
#define TRIB_TOTAL_BLOCKS    16384U
#define TRIB_BITMAP_BYTES    (TRIB_TOTAL_BLOCKS / 8U) /* 2048 */
#define TRIB_EPOCH_ID_MAX    64U
#define TRIB_DELHIST_MAX     32U

#define TRIB_MODE_UNCACHED   0U
#define TRIB_MODE_CACHED     1U

#define TRIB_FLAG_FROZEN           (1U << 0)
#define TRIB_FLAG_COVERAGE_VALID   (1U << 1)
#define TRIB_FLAG_EPOCH_PREWARMED  (1U << 2)
#define TRIB_FLAG_READONLY         (1U << 3)
#define TRIB_FLAG_TEST_IO_ERR      (1U << 4)

struct trib_epoch_snapshot {
	__u32 magic;
	__u32 version;
	__u32 mode;
	__u32 flags;
	__u64 epoch_gen;
	__u64 io_errors;
	__u64 open_file_count;
	__u64 logical_reads;
	__u64 logical_writes;
	__u64 cache_page_hits;
	__u64 cache_page_misses;
	__u64 dcache_hits;
	__u64 dcache_neg_hits;
	__u64 dcache_misses;
	__u64 bdev_reads;
	__u64 bdev_writes;
	__u64 unsupported_ops;
	__u64 collisions;
	__u64 deleted_count;
	char  epoch_id[TRIB_EPOCH_ID_MAX];
	__u8  read_bitmap[TRIB_BITMAP_BYTES];
	__u8  write_bitmap[TRIB_BITMAP_BYTES];
};

struct trib_bitmap_seed {
	__u32 magic;
	__u32 version;
	__u64 prior_epoch_gen;
	__u8  read_bitmap[TRIB_BITMAP_BYTES];
	__u8  write_bitmap[TRIB_BITMAP_BYTES];
};

struct trib_delhist_entry {
	__u32 slot;
	__u32 action; /* 1=delete, 2=reuse */
	__u64 generation;
	char  name[256];
};

struct trib_delhist_buf {
	__u32 magic;
	__u32 count;
	struct trib_delhist_entry entries[TRIB_DELHIST_MAX];
};

#define TRIB_IOC_MAGIC              'T'
#define TRIB_IOC_FREEZE             _IO(TRIB_IOC_MAGIC, 1)
#define TRIB_IOC_GET_SNAPSHOT       _IOR(TRIB_IOC_MAGIC, 2, struct trib_epoch_snapshot)
#define TRIB_IOC_SEED_BITMAPS       _IOW(TRIB_IOC_MAGIC, 3, struct trib_bitmap_seed)
#define TRIB_IOC_UNSAFE_RESET_EPOCH _IO(TRIB_IOC_MAGIC, 4)
#define TRIB_IOC_GET_DELHIST        _IOR(TRIB_IOC_MAGIC, 5, struct trib_delhist_buf)
#define TRIB_IOC_INJECT_IO_ERR      _IO(TRIB_IOC_MAGIC, 6)

#endif /* _TRIBUTARY_STABLE_UAPI_H */

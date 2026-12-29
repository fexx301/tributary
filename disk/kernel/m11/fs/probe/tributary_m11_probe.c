// SPDX-License-Identifier: GPL-2.0-only
/*
 * Minimal M11.0 compatibility probe filesystem for Linux 6.18.66 / Virtax 0.1.21.
 * Registers `tributary_m11_probe`, mounts an empty read-only root, exposes
 * build_id via module parameter (/sys/module/tributary_m11_probe/parameters/build_id)
 * and kernel log, unmounts, and unloads cleanly.
 */
#define pr_fmt(fmt) KBUILD_MODNAME ": " fmt

#include <linux/fs.h>
#include <linux/fs_context.h>
#include <linux/init.h>
#include <linux/module.h>

#define TRIB_PROBE_MAGIC 0x54524d31UL /* "TRM1" */

#ifndef TRIB_BUILD_ID
#define TRIB_BUILD_ID "m11-probe-6.18.66-v1"
#endif

static char *build_id = TRIB_BUILD_ID;
module_param(build_id, charp, 0444);
MODULE_PARM_DESC(build_id, "Build identifier for M11.0 compatibility verification");

static int probe_fill_super(struct super_block *sb, struct fs_context *fc)
{
	static struct tree_descr empty_root[] = {
		{ "" }
	};

	sb->s_flags |= SB_RDONLY;
	return simple_fill_super(sb, TRIB_PROBE_MAGIC, empty_root);
}

static int probe_get_tree(struct fs_context *fc)
{
	return get_tree_nodev(fc, probe_fill_super);
}

static const struct fs_context_operations probe_ctx_ops = {
	.get_tree = probe_get_tree,
};

static int probe_init_fs_context(struct fs_context *fc)
{
	fc->ops = &probe_ctx_ops;
	return 0;
}

static struct file_system_type probe_fs_type = {
	.owner           = THIS_MODULE,
	.name            = "tributary_m11_probe",
	.init_fs_context = probe_init_fs_context,
	.kill_sb         = kill_litter_super,
};

static int __init probe_init(void)
{
	int ret = register_filesystem(&probe_fs_type);

	if (ret) {
		pr_err("register_filesystem failed: %d\n", ret);
		return ret;
	}
	pr_info("loaded build_id=%s\n", build_id);
	return 0;
}

static void __exit probe_exit(void)
{
	unregister_filesystem(&probe_fs_type);
	pr_info("unloaded build_id=%s\n", build_id);
}

module_init(probe_init);
module_exit(probe_exit);

MODULE_LICENSE("GPL");
MODULE_AUTHOR("Tributary M11");
MODULE_DESCRIPTION("Minimal M11.0 compatibility probe filesystem");
MODULE_VERSION("0.1.0");

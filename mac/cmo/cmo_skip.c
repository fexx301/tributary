// SPDX-License-Identifier: GPL-2.0-only
// A workaround for the Mac's servers, where a machine's cache maintenance by address on a page of virtax's read-only boot
// files faults, with CM and WnR set. KVM takes it for a write to read-only memory, has no syndrome to emulate it with, and
// KVM_RUN ends in ENOSYS: the machine crashes two seconds into its boot. Mapping the page to read is not enough, the
// instruction faults again. So it is skipped, which is what KVM does for the same instruction outside every slot: the
// machine and its host see this memory through the same caches, so there is nothing to clean.
#include <linux/kprobes.h>
#include <linux/kvm_host.h>
#include <linux/module.h>
#include <asm/kvm_emulate.h>

static atomic_long_t skipped;

static int entry(struct kprobe *p, struct pt_regs *regs)
{
	struct kvm_vcpu *vcpu = (struct kvm_vcpu *)regs->regs[0];
	u64 esr = vcpu->arch.fault.esr_el2;

	if (ESR_ELx_EC(esr) != ESR_ELx_EC_DABT_LOW || (esr & ESR_ELx_ISV) || !(esr & ESR_ELx_CM))
		return 0;
	kvm_incr_pc(vcpu);
	atomic_long_inc(&skipped);
	regs->regs[0] = 1; // handled: run the machine on
	regs->pc = regs->regs[30]; // return from kvm_handle_guest_abort without entering it
	return 1;
}

static struct kprobe probe = { .symbol_name = "kvm_handle_guest_abort", .pre_handler = entry };

static int get(char *to, const struct kernel_param *p) { return sysfs_emit(to, "%ld\n", atomic_long_read(&skipped)); }
static const struct kernel_param_ops ops = { .get = get };
module_param_cb(skipped, &ops, NULL, 0444);

static int __init start(void) { return register_kprobe(&probe); }
static void __exit stop(void) { unregister_kprobe(&probe); }
module_init(start);
module_exit(stop);
MODULE_LICENSE("GPL");
MODULE_DESCRIPTION("KVM: skip cache maintenance that faults, as outside every slot");

# What we ran into in virtax

Notes from building Tributary on virtax 0.1.17 to 0.1.19, 23 December 2026. The first four are ours to live with, and written down for the next person. The last may be worth a fix.

1. **A worker with less than 20 GiB of disk free never finishes booting a machine.** It holds every write back, and says so only in the storage server's log: `the disk's writes wait for room`. `vx machine get` says that init did not answer. GitHub's runners start with 12 to 13 GiB free.
2. **Every seventh point or so of one machine takes as long as the first.** A worker merges a machine's layers of memory past `longest`, 8 unless given, and the next point saves all of the merged memory. `longest = 32`, on each `[[worker]]`, puts that off. In our tests the slow calls went from 1.4 s back to 0.2 s.
3. **The first write to each page after a point costs about 40 us on a nested host,** as the page is copied. Writing 19 MB back into the original took 0.8 s of a merge of 1.0 s. Taking whole pages, on both processors, brought the merge to 0.07 s.
4. **The TypeScript SDK reads its `.proto` files as it runs.** A bundler leaves them out, and the first call fails with ENOENT.
5. **On a Mac's nested KVM, a machine crashes two seconds into its boot:** `cannot run a processor: Function not implemented`. The guest does cache maintenance by address on virtax's boot files, which are a read-only memory slot. That faults with the write bit set, and KVM has no syndrome to emulate it with. [mac/cmo](../mac/cmo) skips the instruction, as KVM does outside every slot. We have not seen it on ARM servers, and have not tried.

One more, not virtax's: LLVM's libomp 21 stops at an assertion in `kmp_affinity.cpp` as it reads the processors of an x86-64 virtax machine. `KMP_AFFINITY=disabled` avoids it.

And one we cannot explain: after 20 points of one machine, with every copy, point and disk removed, 2.4 to 3.0 GiB of the pool stays in use.

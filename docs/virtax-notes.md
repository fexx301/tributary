# What we ran into in virtax

Notes from building Tributary on virtax 0.1.17 to 0.1.19, 23 and 24 December 2026. It runs on 0.1.20 too. Most are ours to live with, and written down for the next person. The Mac one may be worth a fix.

1. **A worker with less than 20 GiB of disk free never finishes booting a machine.** It holds every write back, and says so only in the storage server's log: `the disk's writes wait for room`. `vx machine get` says that init did not answer. GitHub's runners start with 12 to 13 GiB free.
2. **Every seventh point or so of one machine takes as long as the first.** A worker merges a machine's layers of memory past `longest`, 8 unless given, and the next point saves all of the merged memory. `longest = 32`, on each `[[worker]]`, puts that off, and in our tests on one server the slow calls went from 1.4 s back to 0.2 s. **On two servers it is the wrong thing to do:** a machine made from a point on another worker took about 0.13 s longer to answer for each layer, and 2.5 s longer after 20.
3. **The first write to each page after a point costs about 40 us on a nested host,** as the page is copied. Writing 19 MB back into the original took 0.8 s of a merge of 1.0 s. Taking whole pages, on both processors, brought the merge to 0.07 s.
4. **The TypeScript SDK reads its `.proto` files as it runs.** A bundler leaves them out, and the first call fails with ENOENT.
5. **On a Mac's nested KVM, a machine crashes two seconds into its boot:** `cannot run a processor: Function not implemented`. The guest does cache maintenance by address on virtax's boot files, which are a read-only memory slot. That faults with the write bit set, and KVM has no syndrome to emulate it with. [mac/cmo](../mac/cmo) skips the instruction, as KVM does outside every slot. We have not seen it on ARM servers, and have not tried. virtax 0.1.21 steps over such an instruction itself; we have not run it on a Mac since.

6. **`capture` answers before the memory is saved.** It answered here after 7 to 23 ms, and the machine runs on until the save begins. So a program that goes on when it hears of the point may be saved as one that has gone on: in our test every copy then took itself for the original, in 8 of 11 calls. We wait until a copy has woken, or the point is ready.
7. **A copy on the machine's own worker need not wait for the whole point,** only for its boot disk. On a machine of 256 MiB the last of four copies was asked for 3 to 762 ms before the point was ready, 79 ms at the median of 11 calls. More should be saved the more memory there is; we have not timed that yet.

8. **A machine that is just starting is often refused a point with `disk-not-whole`,** though nothing is wrong with its disk: 34 of 35 machines, for 22 to 93 ms each. The places of its disk are recorded before the disk is recorded as open. We [reported it](https://github.com/boxd-sh/virtax/issues/2008), with a script that shows it, and ask again until it goes through. It was confirmed the same day, and is repaired in 0.1.21.

9. **A machine that always has a point, or a copy, can be captured only some 60 times.** Its layers are then never merged, and at 64 virtax takes no more ([issue 1935](https://github.com/boxd-sh/virtax/issues/1935), found by another). It says so in the machine's `waiting`. Leave a moment now and then with neither.

One more, not virtax's: LLVM's libomp 21 stops at an assertion in `kmp_affinity.cpp` as it reads the processors of an x86-64 virtax machine. `KMP_AFFINITY=disabled` avoids it.

And one that looked like a leak and is none: after 20 points of one machine, with every point removed, 2.4 to 3.2 GiB of the pool is in use. It is the machine's own layers, of memory and of disk. Remove the machine, and it is 0.

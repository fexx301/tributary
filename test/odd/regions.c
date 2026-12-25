// Times every parallel region of a program, and notes what in it makes Tributary leave it at home. It changes nothing.
// A library to load before the program, without Tributary:
//   clang -O2 -fPIC -shared -o regions.so test/odd/regions.c -ldl && REGIONS=regions.txt LD_PRELOAD=$PWD/regions.so PROGRAM
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
typedef void Micro(int32_t *, int32_t *, ...); typedef void Fork(void *, int32_t, Micro *, ...); typedef void Fold(void *, void *);
#define REAL(n) ({ static __typeof__(&n) r; if (!r) r = (__typeof__(&n))dlsym(RTLD_NEXT, #n); r; })
static double now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec / 1e9; }
static struct { void *f; double time, longest; long calls; int flags; } reg[4096]; static int in; static volatile int flags; static double began;
#define A(i) a[i], a[(i)+1], a[(i)+2], a[(i)+3], a[(i)+4], a[(i)+5], a[(i)+6], a[(i)+7]
#define B(i) A(i), A((i)+8), A((i)+16), A((i)+24)
void __kmpc_fork_call(void *loc, int32_t n, Micro *f, ...) {
	void *a[128] = {0}; va_list v; va_start(v, f); for (int i = 0; i < n && i < 128; i++) a[i] = va_arg(v, void *); va_end(v);
	Fork *real = (Fork *)REAL(__kmpc_fork_call); int outer = !in; double t = now(); if (outer) in = 1, flags = 0; else flags |= 64;
	real(loc, n, f, B(0), B(32), B(64), B(96));
	if (!outer) return; in = 0; t = now() - t; size_t i = ((uintptr_t)f * 0x9e3779b97f4a7c15ul) >> 52; while (reg[i].f && reg[i].f != f) i = (i + 1) % 4096;
	reg[i].f = f; reg[i].time += t; reg[i].calls++; reg[i].flags |= flags; if (t > reg[i].longest) reg[i].longest = t;
}
#define HOOK(R, name, params, args, bit) R name params { if (in) flags |= bit; return REAL(name) args; }
HOOK(void, __kmpc_barrier, (void *l, int32_t g), (l, g), 1)
HOOK(void, __kmpc_critical, (void *l, int32_t g, void *k), (l, g, k), 2)
HOOK(int, omp_get_thread_num, (void), (), 4)
HOOK(int32_t, __kmpc_single, (void *l, int32_t g), (l, g), 8)
HOOK(int32_t, __kmpc_master, (void *l, int32_t g), (l, g), 8)
HOOK(int32_t, __kmpc_masked, (void *l, int32_t g, int32_t f), (l, g, f), 8)
HOOK(int32_t, __kmpc_reduce, (void *l, int32_t g, int32_t n, size_t s, void *d, Fold *f, void *k), (l, g, n, s, d, f, k), 16)
__attribute__((constructor)) static void start(void) { began = now(); }
__attribute__((destructor)) static void end(void) {
	double all = now() - began, in5 = 0, in1 = 0, in01 = 0, in001 = 0, total = 0; long calls = 0;
	for (int i = 0; i < 4096; i++) if (reg[i].f) { double each = reg[i].time / reg[i].calls; total += reg[i].time; calls += reg[i].calls;
		if (each >= 5) in5 += reg[i].time; else if (each >= 1) in1 += reg[i].time; else if (each >= 0.1) in01 += reg[i].time; else if (each >= 0.01) in001 += reg[i].time;
	}
	FILE *o = fopen(getenv("REGIONS") ? getenv("REGIONS") : "/dev/stderr", "a"); if (!o) return;
	fprintf(o, "%.1f s in all, %.0f%% of it in %ld regions. Share of the time in regions that last on average >=5 s: %.0f%%, 1-5 s: %.0f%%, 0.1-1 s: %.0f%%, 10-100 ms: %.0f%%, less: %.0f%%\n", all, 100 * total / all, calls, 100 * in5 / all, 100 * in1 / all, 100 * in01 / all, 100 * in001 / all, 100 * (total - in5 - in1 - in01 - in001) / all);
	for (int k = 0; k < 4; k++) { int b = -1; for (int i = 0; i < 4096; i++) if (reg[i].f && (b < 0 || reg[i].time > reg[b].time)) b = i; if (b < 0 || reg[b].time < 0.02 * all) break;
		int f = reg[b].flags; fprintf(o, "    %4.0f%% in one that came %ld times, %.4g s on average, longest %.4g s%s%s%s%s%s%s\n", 100 * reg[b].time / all, reg[b].calls, reg[b].time / reg[b].calls, reg[b].longest, f & 1 ? ", barrier" : "", f & 2 ? ", critical" : "", f & 4 ? ", thread number" : "", f & 8 ? ", single/master" : "", f & 16 ? ", blocking reduction" : "", f & 64 ? ", nested" : ""); reg[b].time = 0; }
	fclose(o);
}

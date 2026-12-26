// Each iteration waits until the one before it is done: plain loads and stores that no copy could answer. It should be found out at once, and not
// when the original has waited long enough.
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#if defined __x86_64__
#define PAUSE() __builtin_ia32_pause()
#else
#define PAUSE() __asm__ volatile("yield")
#endif
int main(void) {
	enum { N = 64 };
	for (int kind = 0; kind < 2; kind++) {
		static _Atomic long done[2][N + 1]; static long x[2][N + 1];
		atomic_store_explicit(&done[kind][0], 1, memory_order_relaxed);
#pragma omp parallel for schedule(static, 1)
		for (int i = 1; i <= N; i++) {
			while (!atomic_load_explicit(&done[kind][i - 1], memory_order_acquire)) if (kind) sched_yield(); else PAUSE();
			x[kind][i] = x[kind][i - 1] + i;
			atomic_store_explicit(&done[kind][i], 1, memory_order_release);
		}
		printf("%ld ", x[kind][N]);
	}
	puts("");
}

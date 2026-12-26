// Each says that it is there, and then looks whether its neighbour is. In no order of things do both find nobody: a fence between the two
// sees to that, or an atomic with memory_order_seq_cst. So 0, for each.
#include <stdatomic.h>
#include <stdio.h>
#include <time.h>
enum { N = 64 };
int main(void) {
	for (int kind = 0; kind < 4; kind++) {
		_Atomic long there[N] = {0}; long saw[N] = {0}; int nobody = 0;
#pragma omp parallel for schedule(static)
		for (int i = 0; i < N; i++) {
			nanosleep(&(struct timespec){0, 1000000}, NULL);
			if (kind == 0) atomic_store_explicit(&there[i], 1, memory_order_relaxed), atomic_thread_fence(memory_order_seq_cst);
			else if (kind == 1) atomic_store(&there[i], 1);
			else if (kind == 2) atomic_fetch_add(&there[i], 1);
			else atomic_store_explicit(&there[i], 1, memory_order_relaxed), __sync_synchronize();
			saw[i] = atomic_load(&there[(i + N / 2) % N]);
		}
		for (int i = 0; i < N / 2; i++) nobody += !saw[i] && !saw[i + N / 2];
		printf("%d ", nobody);
	}
	puts("");
}

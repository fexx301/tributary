// A greedy independent set: a vertex joins unless its neighbour has. That is looked at under a lock which the program makes itself, of
// OpenMP's atomics and their flushes. Of two neighbours that wake in two copies, both would join, and no word is changed by two.
#include <stdio.h>
#include <time.h>
enum { N = 1000 };
static long in[2 * N], lock;
int main(void) {
#pragma omp parallel for schedule(static)
	for (int v = 0; v < 2 * N; v++) { // its neighbour is N away
		long held;
		if (v % 50 == 0) nanosleep(&(struct timespec){0, 2000000}, 0);
		do {
#pragma omp atomic capture acquire
			{ held = lock; lock = 1; }
		} while (held);
		if (!in[(v + N) % (2 * N)]) in[v] = 1;
#pragma omp atomic write release
		lock = 0;
	}
	long both = 0, all = 0;
	for (int v = 0; v < N; v++) both += in[v] && in[v + N], all += in[v] + in[v + N];
	printf("%ld in the set, %ld pairs of neighbours\n", all, both);
}

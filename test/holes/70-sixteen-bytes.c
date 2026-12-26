// A number of 16 bytes that is only ever {1, 0} or {0, 1}. Two copies that wrote one each changed no word in common. Correct: 1.
#include <stdatomic.h>
#include <stdio.h>
#include <time.h>
typedef struct { unsigned long x, y; } Two;
int main(void) {
	static _Atomic Two last;
#pragma omp parallel for schedule(static)
	for (int i = 0; i < 64; i++) {
		nanosleep(&(struct timespec){0, 1000000}, NULL);
		atomic_store_explicit(&last, ((Two){i / 32, 1 - i / 32}), memory_order_relaxed);
	}
	Two now = atomic_load(&last);
	printf("%lu\n", now.x + now.y);
}

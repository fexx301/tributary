// Correct (4 threads, schedule(static)): 8000 different numbers. Tributary, 2 copies: 4000; both copies' thread k draw the same ones.
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
extern int omp_get_thread_num(void);
static uint64_t r[8000];
static int by(const void *a, const void *b) { uint64_t x = *(uint64_t *)a, y = *(uint64_t *)b; return x < y ? -1 : x > y; }
int main(void) { int n = 1;
#pragma omp parallel
	{
		uint64_t seed = 1 + omp_get_thread_num();
#pragma omp for schedule(static) nowait
		for (int i = 0; i < 8000; i++) { seed = seed * 6364136223846793005u + 1442695040888963407u; r[i] = seed; }
	}
	qsort(r, 8000, 8, by);
	for (int i = 1; i < 8000; i++) n += r[i] != r[i - 1];
	printf("%d\n", n); }

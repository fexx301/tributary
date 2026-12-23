// What the other programs leave out: every loop type, a step that is not 1, counting down, several values reduced at once,
// the last iteration's value kept, two regions that build on each other, and a region that must run whole.
#include <omp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
// (lastprivate with a dynamic schedule is left out: libomp 21 alone sometimes keeps no value there)
static double a[5000]; static uint64_t b[5000]; static long c[5000];
int main(void) {
	double sum = 0; long count = 0, most = 0, kept = -1; int threads = 0;
#pragma omp parallel for reduction(+ : sum, count) reduction(max : most) schedule(guided)
	for (long i = 4999; i >= 0; i -= 3) { a[i] = i * 0.5; sum += i; count++; if (i * 7 % 4999 > most) most = i * 7 % 4999; }
#pragma omp parallel for lastprivate(kept)
	for (uint64_t i = 0; i < 5000; i += 2) { b[i] = (uint64_t)(a[i] * 4) + i; kept = i; }
#pragma omp parallel for schedule(static, 8)
	for (unsigned i = 3; i < 4000; i++) c[i] = b[i] + (int)a[i];
#pragma omp parallel
	{
#pragma omp for
		for (int i = 0; i < 5000; i++) a[i] += 1;
#pragma omp for
		for (int i = 0; i < 5000; i++) b[i] += (uint64_t)a[4999 - i];
	}
#pragma omp parallel
	if (omp_get_thread_num() == 0) threads = omp_get_num_threads();
	uint64_t h = 1469598103934665603u;
	for (int i = 0; i < 5000; i++) h = (h ^ (uint64_t)(a[i] * 2) ^ b[i] ^ c[i]) * 1099511628211u;
	printf("%g %ld %ld %ld %d %016lx\n", sum, count, most, kept, threads == omp_get_max_threads(), (unsigned long)h);
}

// Loops that are dealt out: every kind of number and step, uneven work, one after another without waiting, and the last iteration's value.
#include <stdio.h>
#include <stdint.h>
enum { N = 20011 };
static int a[N]; static long b[N]; static unsigned char c[N]; static double d[N];
int main(void) {
	long s = 0, last = -1; unsigned long u = 0;
#pragma omp parallel
	{
#pragma omp for schedule(dynamic) nowait
		for (int i = 0; i < 64; i++) { volatile long x = 0; for (long k = 0; k < (i < 8 ? 4000000 : 1000); k++) x += k; b[i] = x; }
#pragma omp for schedule(guided, 3) nowait
		for (int i = N - 1; i >= 0; i -= 3) a[i] += i;
#pragma omp for schedule(dynamic, 7) nowait
		for (int64_t i = -5000; i < 5000; i++) d[i + 5000] += i * 0.5;
#pragma omp for schedule(dynamic, 100000) nowait
		for (uint64_t i = 0; i < N; i++) c[i] += i;
#pragma omp for schedule(dynamic) nowait
		for (int i = 0; i < 0; i++) a[i] = 99;
	}
#pragma omp parallel for schedule(monotonic : dynamic, 1) lastprivate(last) // without "monotonic", libomp 21 itself may lose the value
	for (int i = 0; i < 1000; i++) last = i * 3L;
#pragma omp parallel for schedule(guided) reduction(+ : s)
	for (int i = 0; i < N; i++) s += a[i] + c[i] + (long)(d[i] * 2);
#pragma omp parallel for schedule(dynamic, 2) reduction(+ : u)
	for (uint32_t i = 4294967295u - 1000; i < 4294967295u; i++) u += i;
	for (int i = 0; i < 64; i++) s ^= b[i] * (i + 1);
	printf("%ld %ld %lu\n", s, last, u);
}

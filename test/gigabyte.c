// Fills a gigabyte with numbers that each take some work, and prints as XSBench does. For speed.sh; the argument is for a smaller one.
#include <omp.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
int main(int c, char **v) {
	long n = (1l << 27) / (c > 1 ? atol(v[1]) : 1);
	double *a = malloc(n * sizeof *a), from = omp_get_wtime();
#pragma omp parallel for schedule(dynamic, 4096)
	for (long i = 0; i < n; i++) {
		double x = 0.1 + 0.8 * i / n;
		for (int k = 0; k < 1000; k++) x = 3.9 * x * (1 - x);
		a[i] = x;
	}
	printf("Runtime: %.3f seconds\n", omp_get_wtime() - from);
	uint64_t sum = 0, bits;
	for (long i = 0; i < n; i++) { memcpy(&bits, &a[i], sizeof bits); sum = (sum ^ bits) * 0x9e3779b97f4a7c15 + i; }
	printf("Verification checksum: %llu\n", (unsigned long long)sum);
}

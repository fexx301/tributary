// Correct: 10000  (2 copies: 5000; each copy does its half of the inner loop of its half of the outer one)
#include <stdio.h>
static long a[100][100];
static void fill(long *r) {
#pragma omp parallel for
	for (int j = 0; j < 100; j++) r[j] = 1; }
int main(void) { long s = 0;
#pragma omp parallel for
	for (int i = 0; i < 100; i++) fill(a[i]);
	for (int i = 0; i < 100; i++) for (int j = 0; j < 100; j++) s += a[i][j];
	printf("%ld\n", s); }

// Memory that a region allocates and frees again is used again, and is not sent.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
int main(void) {
	enum { N = 1024, M = 1 << 18, T = 250000 };
	static double a[N]; double s = 0;
#pragma omp parallel for // for each iteration
	for (int i = 0; i < N; i++) { char *p = malloc(M); memset(p, i, M); long t = 0; for (int k = 0; k < M; k += 64) t += p[k]; a[i] = t; free(p); }
#pragma omp parallel // for each thread, before its loop
	{
		double *table = malloc(T * sizeof *table);
		for (int i = 0; i < T; i++) table[i] = sin(i) + sqrt(i);
#pragma omp for nowait
		for (int i = 0; i < N; i++) for (int k = 0; k < 3000; k++) a[i] += table[(i * 97L + k * 31L) % T];
		free(table);
	}
	for (int i = 0; i < N; i++) s += a[i];
	printf("%.6f\n", s);
}

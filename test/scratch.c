// Each thread has scratch memory of its own, made before the loop and freed after it.
#include <stdio.h>
#include <stdlib.h>
int main(void) {
	enum { N = 2000 };
	static long a[N];
	for (int r = 0; r < 3; r++) {
#pragma omp parallel
		{
			long *own = malloc(5000 * sizeof *own);
#pragma omp for schedule(dynamic, 16) nowait
			for (int i = 0; i < N; i++) {
				for (int k = 0; k < 5000; k++) own[k] = (long)i * k + r;
				for (int k = 0; k < 5000; k++) a[i] += own[k] % 7;
			}
			free(own);
		}
	}
	long s = 0;
	for (int i = 0; i < N; i++) s = s * 31 + a[i];
	printf("%ld\n", s);
}

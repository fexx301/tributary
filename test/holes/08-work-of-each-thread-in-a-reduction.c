// OMP_NUM_THREADS=4. Correct: 1004 (1000 iterations, and one from each of 4 threads). Tributary, 2 copies: 1000 + 8 + 1 = 1009.
#include <stdio.h>
int main(void) { long n = 0;
#pragma omp parallel reduction(+ : n)
	{
		n++;
#pragma omp for nowait
		for (int i = 0; i < 1000; i++) n++;
	}
	printf("%ld\n", n); }

// Correct: 4 threads at most in the second region (OMP_NUM_THREADS=4). Tributary: 8, and slot[4..7] is past the end.
// The clause's push is consumed by libomp's fork, which a merged region without a reduction never makes in the original.
#include <stdio.h>
extern int omp_get_max_threads(void), omp_get_num_threads(void);
static double a[4096];
int main(void) { int got = 0;
#pragma omp parallel for num_threads(8)
	for (int i = 0; i < 4096; i++) a[i] = i;
	int most = omp_get_max_threads(); // a program sizes its per-thread arrays with this
#pragma omp parallel
	{
#pragma omp single
	got = omp_get_num_threads();
	}
	printf("%s\n", got <= most ? "ok" : "more threads than omp_get_max_threads()"); }

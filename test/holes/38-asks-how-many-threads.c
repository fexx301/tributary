// Work of each thread that is done only if there are several: the rehearsal runs on one.
#include <omp.h>
#include <stdio.h>
int main(void) {
	static double a[1000];
	long many = 0, parallel = 0, level = 0;
#pragma omp parallel reduction(+ : many)
	{
		if (omp_get_num_threads() > 1) many += 100;
#pragma omp for nowait
		for (int i = 0; i < 1000; i++) a[i] = i;
	}
#pragma omp parallel reduction(+ : parallel)
	{
		parallel += omp_in_parallel();
#pragma omp for nowait
		for (int i = 0; i < 1000; i++) a[i] += i;
	}
#pragma omp parallel reduction(+ : level)
	{
		level += omp_get_active_level() + omp_get_team_size(1);
#pragma omp for nowait
		for (int i = 0; i < 1000; i++) a[i] += i;
	}
	printf("%ld %ld %ld %g\n", many, parallel, level, a[999]);
}

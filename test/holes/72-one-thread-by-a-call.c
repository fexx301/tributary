// A region gets one thread because the program said so, not in a clause but by a call: then an iteration may go on from the one before.
#include <omp.h>
#include <stdio.h>
#include <time.h>
static long chain(void) {
	long x[65] = {0};
#pragma omp parallel for schedule(static)
	for (int i = 1; i <= 64; i++) { nanosleep(&(struct timespec){0, 1000000}, NULL); x[i] = x[i - 1] + 1; }
	return x[64];
}
int main(void) {
	int threads = omp_get_max_threads(), levels = omp_get_max_active_levels();
	omp_set_num_threads(1);
	long one = chain();
	omp_set_num_threads(threads); omp_set_max_active_levels(0);
	long none = chain();
	omp_set_max_active_levels(levels);
	printf("%ld %ld\n", one, none);
}

// Every iteration writes one byte, slowly enough that all copies take part. Eight of them lie in a word, so two copies change one: that
// is not merged, and runs at home.
#include <stdio.h>
#include <time.h>
int main(void) {
	enum { ALL = 100 };
	char did[ALL] = {0};
	int n = 0;
#pragma omp parallel for
	for (int i = 0; i < ALL; i++) {
		nanosleep(&(struct timespec){0, 20000000}, 0);
		did[i] = 1;
	}
	for (int i = 0; i < ALL; i++) n += did[i];
	printf("%d (want %d)\n", n, ALL);
}

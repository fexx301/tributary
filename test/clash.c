// Every iteration adds to one number, slowly enough that all copies take part. No merge of that can be right, so it runs at home.
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
int main(int c, char **v) {
	int all = c > 1 ? atoi(v[1]) : 100;
	long n = 0;
#pragma omp parallel for
	for (int i = 0; i < all; i++) {
		nanosleep(&(struct timespec){0, 20000000}, 0);
#pragma omp atomic
		n++;
	}
	printf("%ld (want %d)\n", n, all);
}

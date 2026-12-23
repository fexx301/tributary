// Which thread did what, asked in other ways than omp_get_thread_num.
#define _GNU_SOURCE
#include <omp.h>
#include <pthread.h>
#include <stdio.h>
#include <unistd.h>
static int kinds(long *who) { int n = 0; for (int i = 0; i < 64; i++) { int j = 0; while (who[j] != who[i]) j++; n += j == i; } return n; }
int main(void) {
	static long who[64];
#pragma omp parallel for schedule(static)
	for (int i = 0; i < 64; i++) who[i] = gettid();
	printf("%d ", kinds(who));
#pragma omp parallel for schedule(static)
	for (int i = 0; i < 64; i++) who[i] = (long)pthread_self();
	printf("%d ", kinds(who));
#pragma omp parallel for schedule(static)
	for (int i = 0; i < 64; i++) who[i] = omp_get_ancestor_thread_num(1);
	printf("%d\n", kinds(who));
}

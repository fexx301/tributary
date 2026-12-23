// What each thread keeps under a key, counted in the main thread afterwards.
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
static pthread_key_t k;
static double a[1000];
static double *own(void) { double *p = pthread_getspecific(k); if (!p) pthread_setspecific(k, p = calloc(8, 8)); return p; }
int main(void) {
	pthread_key_create(&k, 0);
#pragma omp parallel for schedule(static)
	for (int i = 0; i < 1000; i++) { own()[0] += 1; a[i] = i; }
	printf("%g\n", own()[0]);
}

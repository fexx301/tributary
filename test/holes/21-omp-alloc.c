// Correct: 4096. Tributary: 0. omp_alloc (and kmp_malloc, __kmpc_alloc) allocates inside libomp, so from libc's heap.
#include <stdio.h>
#include <string.h>
extern void *omp_alloc(size_t, size_t);
int main(void) { long s = 0; char *a = omp_alloc(4096, 1 /* omp_default_mem_alloc */); memset(a, 0, 4096);
#pragma omp parallel for
	for (int i = 0; i < 4096; i++) a[i] = 1;
	for (int i = 0; i < 4096; i++) s += a[i];
	printf("%ld\n", s); }

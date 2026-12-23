// Correct: 1048576. Tributary: 0. Map too much, unmap the head (2 MB alignment, a guard page): forget() then drops all of it.
#include <stdio.h>
#include <sys/mman.h>
int main(void) { enum { N = 1 << 20 }; long s = 0;
	char *got = mmap(NULL, N + 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0), *a = got + 4096;
	munmap(got, 4096);
#pragma omp parallel for
	for (int i = 0; i < N; i++) a[i] = 1;
	for (int i = 0; i < N; i++) s += a[i];
	printf("%ld\n", s); }

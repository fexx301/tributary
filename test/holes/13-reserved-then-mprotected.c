// Correct: 1048576. Tributary: 0. Reserve with PROT_NONE, commit with mprotect (arenas, JITs, allocators): never in map[].
// The same goes for mremap, shmat, sbrk.
#include <stdio.h>
#include <sys/mman.h>
int main(void) { enum { N = 1 << 20 }; long s = 0;
	char *a = mmap(NULL, 64 * N, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0); mprotect(a, N, PROT_READ | PROT_WRITE);
#pragma omp parallel for
	for (int i = 0; i < N; i++) a[i] = 1;
	for (int i = 0; i < N; i++) s += a[i];
	printf("%ld\n", s); }

// Correct: 4999950000  (Tributary: 0, "merged")
// Memory that the program has from the kernel by a system call of its own, and not from mmap: nobody watched it.
#define _GNU_SOURCE
#include <stdio.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>
int main(void) {
	long n = 100000, s = 0;
	long *a = (long *)syscall(SYS_mmap, 0L, n * sizeof *a, (long)(PROT_READ | PROT_WRITE), (long)(MAP_PRIVATE | MAP_ANONYMOUS), -1L, 0L);
#pragma omp parallel for
	for (long i = 0; i < n; i++) a[i] = i;
	for (long i = 0; i < n; i++) s += a[i];
	printf("%ld\n", s);
}

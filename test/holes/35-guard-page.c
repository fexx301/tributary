// Memory with a page behind it that must not be touched, and which must still be so after the region.
#include <setjmp.h>
#include <signal.h>
#include <stdio.h>
#include <sys/mman.h>
static sigjmp_buf back;
static void hit(int s) { siglongjmp(back, 1); }
int main(void) {
	size_t n = 64 * 4096;
	unsigned char *p = mmap(0, n + 4096, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	mprotect(p + n, 4096, PROT_NONE);
#pragma omp parallel for
	for (long i = 0; i < n; i++) p[i] = i;
	long s = 0;
	for (long i = 0; i < n; i++) s += p[i] * (i % 7);
	signal(SIGSEGV, hit);
	if (!sigsetjmp(back, 1)) { p[n] = 1; puts("the guard is gone"); }
	printf("%ld\n", s);
}

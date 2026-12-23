// Memory that is written and run: a copy that opened it for writing alone would fault for ever.
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#if defined __x86_64__
static const unsigned char seven[] = {0xb8, 7, 0, 0, 0, 0xc3};
#else
static const unsigned seven[] = {0x528000e0, 0xd65f03c0};
#endif
int main(void) {
	long s = 0;
	for (int both = 0; both < 2; both++) {
		void *p = mmap(0, 4096, PROT_READ | PROT_WRITE | (both ? PROT_EXEC : 0), MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
		memcpy(p, seven, sizeof seven);
		__builtin___clear_cache(p, (char *)p + sizeof seven);
		if (!both) mprotect(p, 4096, PROT_READ | PROT_EXEC);
		int (*f)(void) = (int (*)(void))p;
#pragma omp parallel for reduction(+ : s)
		for (int i = 0; i < 1000; i++) s += f();
	}
	printf("%ld\n", s);
}

// Stands in for a busy machine with OMP_DYNAMIC=true, where libomp gives the copies teams of different sizes: here every copy
// with an odd process number gets 5 threads, whatever the others get.
#define _GNU_SOURCE
#include <dlfcn.h>
#include <unistd.h>
extern void omp_set_num_threads(int) __attribute__((weak));
static int first;
__attribute__((constructor)) static void begin(void) { first = getpid(); }
void __kmpc_fork_call(void *l, int n, void *f, void *a, void *b, void *c, void *d, void *e, void *g, void *h) {
	static void (*real)(void *, int, void *, ...);
	if (!real) real = (void (*)(void *, int, void *, ...))dlsym(RTLD_NEXT, "__kmpc_fork_call");
	int me = getpid();
	if (me != first && me % 2) omp_set_num_threads(5);
	real(l, n, f, a, b, c, d, e, g, h);
}

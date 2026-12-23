// The last call of a constructor returns to libc, so it looks as if libc had made it.
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
enum { N = 100000, M = 1 << 20 };
static double *a;
static char *b;
static pthread_once_t once = PTHREAD_ONCE_INIT;
__attribute__((constructor)) static void first(void) { posix_memalign((void **)&a, 64, N * sizeof *a); }
static void commit(void) { mprotect(b, M, PROT_READ | PROT_WRITE); }
int main(void) {
	b = mmap(0, 64 * M, PROT_NONE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	pthread_once(&once, commit);
#pragma omp parallel for
	for (int i = 0; i < N; i++) a[i] = i;
#pragma omp parallel for
	for (int i = 0; i < M; i++) b[i] = 1;
	double s = 0;
	for (int i = 0; i < N; i++) s += a[i];
	for (int i = 0; i < M; i++) s += b[i];
	printf("%.0f\n", s);
}

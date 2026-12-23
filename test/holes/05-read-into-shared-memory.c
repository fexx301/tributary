// Correct: 1048576. Tributary: 0. pread() into a page that is still read-only answers EFAULT; nothing marks the page, nothing is refused.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
int main(void) { enum { N = 1 << 20, B = 1 << 16 }; char *a = calloc(N, 1), *b = malloc(N); long s = 0; memset(b, 1, N);
	FILE *f = tmpfile(); fwrite(b, 1, N, f); fflush(f); int fd = fileno(f);
#pragma omp parallel for
	for (int i = 0; i < N / B; i++) (void)!pread(fd, a + (long)i * B, B, (long)i * B);
	for (int i = 0; i < N; i++) s += a[i];
	printf("%ld\n", s); }

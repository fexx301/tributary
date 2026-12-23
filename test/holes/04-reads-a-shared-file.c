// Correct: 499500. Tributary, 2 copies: 250000. Both copies read on from the same place, so the second half of the file is never read.
// The file is in stdio's buffer (4 KB, libc's own heap) before the region, so not even a read() happens inside it.
#include <stdio.h>
int main(void) { FILE *f = tmpfile(); long s = 0; char line[32];
	for (int i = 0; i < 1000; i++) fprintf(f, "%d\n", i);
	rewind(f); (void)!fgets(line, sizeof line, f); // the 0
#pragma omp parallel for private(line) reduction(+ : s)
	for (int i = 1; i < 1000; i++) if (fgets(line, sizeof line, f)) { int v; sscanf(line, "%d", &v); s += v; }
	printf("%ld\n", s); }

// Regions that write: to standard error (passed on), to standard output and to a file (run at home, once).
#include <stdio.h>
#include <string.h>
int main(int n, char **given) {
	long sum = 0; static long a[64];
	printf("before ");
#pragma omp parallel for reduction(+ : sum)
	for (int i = 0; i < 64; i++) { a[i] = i; sum += i; if (i % 16 == 0) fprintf(stderr, "said %d\n", i); }
#pragma omp parallel for schedule(static, 1)
	for (int i = 0; i < 8; i++) if (i == 5) printf("five ");
	FILE *f = tmpfile();
#pragma omp parallel for
	for (int i = 0; i < 8; i++) if (i == 3) { fputs("three", f); fflush(f); }
	char b[16] = ""; rewind(f); fgets(b, sizeof b, f);
	long all = 0; for (int i = 0; i < 64; i++) all += a[i];
	printf("%ld %ld %.5s\n", sum, all, b); // copies of a process share the open file, so there it is in it twice; copies of a machine have disks of their own
}

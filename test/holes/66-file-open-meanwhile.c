// A file is open while the loop runs, and libc keeps notes on it among the program's memory
#include <stdio.h>
#include <stdlib.h>
int main(void) {
	FILE *f = tmpfile(); fprintf(f, "begun, ");
	long *a = malloc(50000 * sizeof *a), s = 0;
#pragma omp parallel for
	for (int i = 0; i < 50000; i++) a[i] = 3L * i;
	for (int i = 0; i < 50000; i++) s += a[i];
	fprintf(f, "sum %ld\n", s); rewind(f);
	char t[64]; printf("%s", fgets(t, sizeof t, f));
}

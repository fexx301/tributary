// A second FILE that writes to standard output.
#include <stdio.h>
static double a[1000];
int main(void) {
	FILE *out = fdopen(1, "w");
#pragma omp parallel for
	for (int i = 0; i < 1000; i++) { a[i] = i; if (i == 5) fprintf(out, "at five\n"); }
	fprintf(out, "%g\n", a[999]);
	fclose(out);
}

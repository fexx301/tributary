// Something to do at the program's end, left inside a region.
#include <stdio.h>
#include <stdlib.h>
static double a[1000];
static void bye(void) { puts("bye"); }
int main(void) {
#pragma omp parallel for
	for (int i = 0; i < 1000; i++) { a[i] = i; if (i == 700) atexit(bye); }
	printf("%g\n", a[999]);
}

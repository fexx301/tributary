// Correct: 1000. Tributary: whatever is at those addresses in the original's libc heap (or a crash).
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
int main(void) { static char *name[1000]; int right = 0; char want[32];
#pragma omp parallel for
	for (int i = 0; i < 1000; i++) (void)!asprintf(&name[i], "file-%06d.dat", i);
	for (int i = 0; i < 1000; i++) { snprintf(want, sizeof want, "file-%06d.dat", i); right += !strcmp(name[i], want); }
	printf("%d\n", right); }

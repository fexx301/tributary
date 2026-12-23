// Correct: 0 files left. Tributary on machines: 8, "merged". unlink, rename, mkdir, chmod write no bytes that /proc/self/io counts.
#include <stdio.h>
#include <unistd.h>
int main(void) { char n[32]; int left = 0; for (int i = 0; i < 8; i++) { sprintf(n, "part%d", i); fclose(fopen(n, "w")); }
#pragma omp parallel for private(n)
	for (int i = 0; i < 8; i++) { sprintf(n, "part%d", i); unlink(n); }
	for (int i = 0; i < 8; i++) { sprintf(n, "part%d", i); left += !access(n, F_OK); }
	printf("%d\n", left); }

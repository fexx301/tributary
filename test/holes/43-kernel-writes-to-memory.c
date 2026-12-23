// System calls that write to the program's memory, where a write is not seen but refused.
#include <stdio.h>
#include <sys/resource.h>
int main(void) {
	static struct rlimit r[16];
#pragma omp parallel for
	for (int i = 0; i < 16; i++) getrlimit(i, &r[i]);
	int ok = 0;
	for (int i = 0; i < 16; i++) ok += r[i].rlim_max != 0;
	printf("%d\n", ok);
}

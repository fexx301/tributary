// A region for one thread, where each iteration goes on from what the last one left.
#include <stdio.h>
int main(void) {
	static unsigned a[1000]; unsigned x = 1;
#pragma omp parallel for num_threads(1) firstprivate(x)
	for (int i = 0; i < 1000; i++) a[i] = x = x * 1103515245 + 12345;
	printf("%u %u\n", a[499], a[999]);
}

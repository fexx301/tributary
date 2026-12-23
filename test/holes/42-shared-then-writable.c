// A shared mapping that is made writable only later: copies would write to the file itself.
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>
int main(void) {
	char name[] = "/tmp/tributaryXXXXXX";
	int f = mkstemp(name);
	unlink(name);
	if (ftruncate(f, 8192)) return 1;
	long *p = mmap(0, 8192, PROT_READ, MAP_SHARED, f, 0), c = 0, s = 0;
	mprotect(p, 8192, PROT_READ | PROT_WRITE);
#pragma omp parallel for
	for (int i = 0; i < 1000; i++) {
		p[i] += 1;
#pragma omp atomic
		c++;
	}
	for (int i = 0; i < 1000; i++) s += p[i];
	printf("%ld %ld\n", s, c);
}

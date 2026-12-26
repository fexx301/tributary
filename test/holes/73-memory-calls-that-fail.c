// The kernel refuses to protect or to unmap a page, and nothing has changed: it can be written as before. Correct: 64, each time.
#define _GNU_SOURCE
#include <stdio.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
static int written(int how) {
	char *p = mmap(NULL, 8192, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
	int failed = how == 0 ? mprotect(p, 4096, PROT_READ | PROT_GROWSDOWN | PROT_GROWSUP) : how == 1 ? mprotect(p + 1, 4096, PROT_READ) : munmap(p + 1, 4096), n = 0;
	if (!failed) return -1;
#pragma omp parallel for schedule(static)
	for (int i = 0; i < 64; i++) { nanosleep(&(struct timespec){0, 1000000}, NULL); p[64 * i] = 1; }
	for (int i = 0; i < 64; i++) n += p[64 * i];
	return n;
}
int main(void) {
	for (int how = 0; how < 3; how++) { // each in a process where none has failed yet
		fflush(stdout);
		if (!fork()) { printf("%d ", written(how)); fflush(stdout); _exit(0); }
		wait(NULL);
	}
	puts("");
}

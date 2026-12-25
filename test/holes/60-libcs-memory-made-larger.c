// Correct: 3064111104  (Tributary: a crash, after "merged")
// Memory that libc made for itself, and that the program makes larger in the loop: where it is then, only the copy's libc knows.
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
int main(void) {
	static char *p[400]; unsigned h = 0;
	for (int i = 0; i < 400; i++) p[i] = realpath("/", 0);
#pragma omp parallel for
	for (int i = 0; i < 400; i++) { p[i] = realloc(p[i], 9000 + i); memset(p[i], 'a' + i % 26, 8000); p[i][8000] = 0; }
	for (int i = 0; i < 400; i++) for (char *c = p[i]; *c; c++) h = h * 31 + *c;
	printf("%u\n", h);
}

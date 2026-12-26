// Memory that libc allocates in the loop, and that the program keeps
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <wchar.h>
enum { N = 1000 };
static wchar_t *number[N]; static char *word[N], *path[N];
int main(void) {
#pragma omp parallel for
	for (int i = 0; i < N; i++) {
		wchar_t t[32]; char s[32];
		swprintf(t, 32, L"number %d", i); number[i] = wcsdup(t);
		sprintf(s, "  word%d  ", i); sscanf(s, "%ms", &word[i]);
	}
	long s = 0;
	for (int i = 0; i < N; i++) { for (wchar_t *p = number[i]; *p; p++) s = (s * 31 + *p) % 1000003; for (char *p = word[i]; *p; p++) s = (s * 31 + *p) % 1000003; free(number[i]); free(word[i]); }
	printf("%ld\n", s);
}

// Memory that libc allocates for the program before the loops, which they then write to: a table, a tree, texts, and a stream in memory
#define _GNU_SOURCE
#include <search.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <wchar.h>
enum { N = 2000 };
static char name[N][16]; static long key[N], other[N], **node[N];
static int by_value(const void *a, const void *b) { long x = *(const long *)a, y = *(const long *)b; return (x > y) - (x < y); }
static long sum(const char *p, size_t n) { long s = 0; for (size_t i = 0; i < n; i++) s = (s * 31 + p[i]) % 1000003; return s; }
int main(void) {
	void *root = NULL; char *text, *more; size_t n, m; wchar_t wide[N + 1] = {0};
	hcreate(2 * N);
	for (int i = 0; i < N; i++) {
		sprintf(name[i], "word%d", i); hsearch((ENTRY){name[i], NULL}, ENTER);
		key[i] = other[i] = i * 7919L % N; node[i] = tsearch(&key[i], &root, by_value); wide[i] = L'a' + i % 26;
	}
	FILE *f = open_memstream(&text, &n); for (int i = 0; i < N; i++) fprintf(f, "%07d", i);
	fclose(f);
	FILE *open = open_memstream(&more, &m); fprintf(open, "begun, "); fflush(open);
	wchar_t *mine = wcsdup(wide); char *path = realpath("/usr/lib/..", NULL), *here = getcwd(NULL, 0); int long_path = strlen(path);
#pragma omp parallel for
	for (int i = 0; i < N; i++) { hsearch((ENTRY){name[i], NULL}, FIND)->data = (void *)(3L * i + 1); *node[i] = &other[i]; }
#pragma omp parallel for schedule(static, 512)
	for (int i = 0; i < 7 * N; i++) { text[i] = '9' - (text[i] - '0'); if (i < N) mine[i] -= L'a' - L'A'; if (i < long_path) path[i] = 'x'; }
#pragma omp parallel for
	for (int i = 0; i < N; i++) { key[i]++; if (i == N / 2) fprintf(open, "found %d, ", i); }
	fprintf(open, "done"); fclose(open);
	long data = 0, moved = 0;
	for (int i = 0; i < N; i++) data += (long)hsearch((ENTRY){name[i], NULL}, FIND)->data, moved += *node[i] == &other[i];
	printf("%ld %ld %ld %ld %s [%s] %d\n", data, moved, sum(text, n), sum((char *)mine, N * sizeof *mine), path, more, here[0]);
}

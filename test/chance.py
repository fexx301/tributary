# chance.py DIRECTORY FIRST COUNT: writes programs of a few parallel loops each, chosen by their number. Every one of them has the same answer with any
# number of threads. Left out is lastprivate with a dynamic schedule: libomp 21 gets that wrong now and then by itself.
import random, sys

HEAD = '''#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>
enum { N = %d };
static long A[N], A2[N], sum; static double B[N]; static int C[N], *R[N]; static char *T[N]; static wchar_t *W[N];
static int up(const void *a, const void *b) { long x = *(const long *)a, y = *(const long *)b; return (x > y) - (x < y); }
int main(void) {
	for (int i = 0; i < N; i++) A[i] = i * 7919L %% 10007;
'''
TAIL = '''	unsigned long h = sum;
	for (int i = 0; i < N; i++) {
		unsigned long b; memcpy(&b, &B[i], 8); h = ((h * 31 + A[i]) * 31 + C[i]) * 31 + b;
		for (char *p = T[i]; p && *p; p++) h = h * 31 + *p;
		for (wchar_t *p = W[i]; p && *p; p++) h = h * 31 + *p;
		if (R[i]) for (int k = 0; k <= R[i][0]; k++) h = h * 31 + R[i][k];
	}
	printf("%016lx\\n", h);
}
'''

def program(number):
    r = random.Random(number); n = r.choice([300, 701, 1500, 4000]); loops = []
    fixed = ['', 'schedule(static)', 'schedule(static, 1)', 'schedule(static, 3)', 'schedule(static, 64)', 'schedule(auto)']
    any_ = fixed + ['schedule(dynamic, 1)', 'schedule(dynamic, 5)', 'schedule(dynamic, 32)', 'schedule(guided)', 'schedule(nonmonotonic : dynamic)']
    text = ['strdup(t)', '(asprintf(&p, "%s-%d", t, i), p)', '(p = malloc(strlen(t) + 1), strcpy(p, t))', '(sscanf(t, "%ms", &p), p)',
            '(p = calloc(1, 64), strcat(p, t))', '(p = realloc(NULL, strlen(t) + 9), strcpy(p, t))']
    for _ in range(r.randint(2, 6)):
        c, s, f, t = r.randint(2, 9), r.choice(any_), r.choice(fixed), r.choice(text)
        each = 'for (int i = 0; i < N; i++)'; p = '#pragma omp parallel for ' + s
        loops.append(r.choice([
            f'{p}\n{each} A[i] = A[i] * {c} + i;',
            f'{p}\nfor (int i = N - 1; i >= 0; i--) B[i] = B[i] / {c} + i * 0.5 + A[i] % 97;',
            # texts, by all that libc and the program can allocate them with
            f'{p}\n{each} {{ char t[64], *p; sprintf(t, "w%dx%ld", i, A[i] % {c * 100}); free(T[i]); T[i] = {t}; }}',
            f'{p}\n{each} {{ wchar_t t[64]; swprintf(t, 64, L"n%d/%ld", i, A[i] % {c * 50}); free(W[i]); W[i] = wcsdup(t); }}',
            f'{{ long s = {c};\n{p} reduction(+ : s)\n{each} s += A[i] % {c * 31}; sum = sum * 31 + s; }}',
            f'{{ long s = -1;\n{p} reduction(max : s) reduction(^ : sum)\n{each} {{ long x = A[i] % {c * 7919}; if (x > s) s = x; sum ^= x * {c}; }} sum = sum * 31 + s; }}',
            f'#pragma omp parallel for collapse(2) {s}\nfor (int i = 0; i < N / 50; i++) for (int k = 0; k < 50; k++) A[i * 50 + k] += i * {c} - k;',
            f'#pragma omp parallel\n{{\n#pragma omp for nowait {s}\n{each} A[i] ^= i * {c}L;\n#pragma omp for nowait {r.choice(any_)}\n{each} B[i] += i % {c};\n}}',
            f'{{ long last = 0;\n#pragma omp parallel for {f} lastprivate(last)\n{each} {{ last = A[i] + {c}; C[i] = last % 1000; }} sum = sum * 31 + last; }}',
            f'{p}\nfor (int i = 1; i < N - 1; i++) A2[i] = A[i - 1] * {c} + A[i + 1];\nmemcpy(A, A2, sizeof A);',
            f'{p}\nfor (int i = 0; i < N / 100; i++) qsort(A + i * 100, 100, sizeof *A, up);',
            f'{p}\n{each} {{ int n = i % 7 * {c} + 1; R[i] = realloc(R[i], (n + 1) * sizeof(int)); R[i][0] = n; for (int k = 1; k <= n; k++) R[i][k] = i * k; }}',
            f'{p}\n{each}\n#pragma omp atomic\nsum += i * {c}L;',
            f'{p}\n{each}\n#pragma omp critical\nsum += i % {c};',
            f'{{ char *m; size_t n; FILE *f = open_memstream(&m, &n); {each} fprintf(f, "%08d", i * {c}); fclose(f);\n{p}\nfor (long i = 7; i < (long)n; i += 8) m[i] = \'a\' + (m[i] + {c}) % 26;\n'
            'for (size_t i = 0; i < n; i++) sum = sum * 31 + m[i]; free(m); }']))
    return HEAD % n + ''.join('\t' + line + '\n' for loop in loops for line in loop.split('\n')).replace('\t#', '#') + TAIL

for number in range(int(sys.argv[2]), int(sys.argv[2]) + int(sys.argv[3])):
    with open(f'{sys.argv[1]}/p{number}.c', 'w') as f: f.write(program(number))

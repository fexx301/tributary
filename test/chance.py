# chance.py DIRECTORY FIRST COUNT: writes programs of a few parallel loops each, chosen by their number: every third in C++, the others in C. Every one of
# them has the same answer with any number of threads. Left out are lastprivate with a dynamic schedule, which libomp 21 gets wrong now and then by itself,
# and the reduction of an array with one or with auto, for which Clang 21 makes wrong code at -O2.
import random, sys

HEAD = '''#define _GNU_SOURCE
#include <complex.h>
#include <malloc.h>
#include <omp.h>
#include <setjmp.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <time.h>
#include <wchar.h>
enum { N = %d };
static long A[N], A2[N], sum; static double B[N]; static int C[N], *R[N]; static char *T[N]; static wchar_t *W[N];
static int up(const void *a, const void *b) { long x = *(const long *)a, y = *(const long *)b; return (x > y) - (x < y); }
typedef struct Node { struct Node *next; long v; } Node;
typedef struct { atomic_int held; atomic_flag flag; long seat[2]; } Pair;
typedef struct { char a[3]; short b; unsigned c : 5, d : 11; } Small;
#pragma omp declare reduction(widest : long : omp_out = omp_out > omp_in ? omp_out : omp_in) initializer(omp_priv = -1)
typedef struct { long *at; int n; } Some; // what a loop collects, by means of C
static void join(Some *to, Some *from) { if (from->n) { to->at = realloc(to->at, (to->n + from->n) * 8); memcpy(to->at + to->n, from->at, from->n * 8); to->n += from->n; } if (to != from) free(from->at), from->at = NULL, from->n = 0; }
#pragma omp declare reduction(join : Some : join(&omp_out, &omp_in)) initializer(omp_priv = (Some){0})
static long fib(int n) { long a, b; if (n < 2) return n;
#pragma omp task shared(a) if(n > 9)
	a = fib(n - 1);
	b = fib(n - 2);
#pragma omp taskwait
	return a + b; }
static void part(long *a, int n, int by) { // a loop for whoever calls it, from inside a region
#pragma omp for nowait
	for (int i = n - 1; i >= 0; i--) a[i] = a[i] %% 20011 + by;
}
static long dig(jmp_buf up, long n) { long here[8]; for (int i = 0; i < 8; i++) here[i] = n + i; if (n > 40) longjmp(up, 1 + here[n %% 8] %% 7); return dig(up, n + 9) + here[3]; }
static void deep(int depth, long *all) { // a region some frames down, that writes to one of them
	long own[64] = {0};
	if (depth) { deep(depth - 1, own); for (int i = 0; i < 64; i++) all[i] += own[i] * 3 + depth; return; }
#pragma omp parallel for
	for (int i = 0; i < 64; i++) all[i] += A[i] %% 101;
}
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
        take, let = r.choice([('while (atomic_exchange(&o->held, 1));', 'atomic_store(&o->held, 0);'), ('while (atomic_flag_test_and_set(&o->flag));', 'atomic_flag_clear(&o->flag);'),
            ('while (atomic_fetch_add(&o->held, 1)) atomic_fetch_sub(&o->held, 1);', 'atomic_fetch_sub(&o->held, 1);'),
            ('for (int no = 0; !atomic_compare_exchange_weak(&o->held, &no, 1); no = 0);', 'atomic_store_explicit(&o->held, 0, memory_order_release);')])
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
            'for (size_t i = 0; i < n; i++) sum = sum * 31 + m[i]; free(m); }',
            # locks and lists of its own making. Each half of the loop wants the other half's seat, and one of the two gets it
            f'{{ {r.choice(["", "static "])}Pair q[N / 2]; memset(q, 0, sizeof q);\n{p}\nfor (int i = 0; i < N / 2 * 2; i++) {{ Pair *o = &q[i % (N / 2)]; int side = i / (N / 2); '
            f'{take} if (!o->seat[!side]) o->seat[side] = 1; {let} }} for (int i = 0; i < N / 2; i++) sum += (q[i].seat[0] + q[i].seat[1]) * {c}; }}',
            f'{{ _Atomic(Node *) head = NULL;\n{p}\n{each} {{ Node *o = malloc(sizeof *o); o->v = A[i] % {c * 11}; o->next = head; while (!atomic_compare_exchange_weak(&head, &o->next, o)); }}\n'
            'for (Node *o = head, *next; o; o = next) sum += o->v, next = o->next, free(o); }',
            f'{{ static long order[N]; long k = 0;\n{p}\n{each} {{ long at;\n#pragma omp atomic capture\nat = k++;\norder[at] = A[i]; }} qsort(order, N, sizeof *order, up); for (int i = 0; i < N; i++) sum = sum * 31 + order[i]; }}',
            f'{{ static unsigned long bits[N / 64 + 1]; memset(bits, 0, sizeof bits);\n{p}\n{each} if (A[i] % {c})\n#pragma omp atomic\nbits[i / 64] |= 1ul << i % 64;\nfor (int i = 0; i <= N / 64; i++) sum ^= bits[i] * {c}; }}',
            f'{{ static atomic_long there[N]; static long saw[N]; for (int i = 0; i < N; i++) there[i] = 0;\n{p}\nfor (int i = 0; i < N / 2 * 2; i++) {{ int o = (i + N / 2) % (N / 2 * 2); '
            + r.choice(['atomic_store(&there[i], 1);', 'atomic_store_explicit(&there[i], 1, memory_order_relaxed); atomic_thread_fence(memory_order_seq_cst);', 'atomic_fetch_add(&there[i], 1);'])
            + ' saw[i] = there[o]; } for (int i = 0; i < N / 2; i++) sum += !saw[i] && !saw[i + N / 2]; }',
            # what a thread gets of the loop, for a program that knows how many there are
            f'{{ long wrong = 0; int mine = 0;\n#pragma omp parallel for schedule(static, 1) firstprivate(mine) reduction(+ : wrong)\n{each} wrong += mine++ != i / omp_get_num_threads();\nsum += wrong; }}',
            f'{{ int all = omp_get_max_threads(), mine = 0; long wrong = 0;\n#pragma omp parallel for schedule(static, 1) firstprivate(mine) reduction(+ : wrong)\n{each} {{ wrong += mine++ != i / all; A[i] += {c}; }}\nsum += wrong; }}',
            f'{{ int was = omp_get_max_threads(); omp_set_num_threads(1);\n#pragma omp parallel for {f}\nfor (int i = 1; i < N; i++) A[i] = (A[i] + A[i - 1]) % 10007;\nomp_set_num_threads(was); }}',
            f'#pragma omp parallel\n{{\n#pragma omp for nowait {f if "static" in f else fixed[1]}\n{each} A2[i] = A[i] * {c};\n#pragma omp for nowait {f if "static" in f else fixed[1]}\n{each} A[i] = A2[i] - i;\n}}',
            # what a thread has done, added up after its loop
            f'#pragma omp parallel\n{{ long mine = 0;\n#pragma omp for nowait {s}\n{each} mine += A[i] % {c * 3};\n' + r.choice(['', 'if (mine)']) + r.choice(['\n#pragma omp critical\n', '\n#pragma omp atomic\n']) + 'sum += mine;\n}',
            # numbers smaller than a word side by side, and larger ones
            f'{{ static Small v[N];\n{p}\n{each} {{ v[i].a[i % 3] = A[i]; v[i].b += i; v[i].c = i; v[i].d ^= A[i]; }}\n{each} sum = sum * 31 + v[i].a[0] + v[i].b * 7 + v[i].c + v[i].d; }}',
            f'{{ unsigned char v[N];\n{p}\nfor (int i = 0; i < N / 13; i++) memset(v + i * 13, i * {c}, 13);\nfor (int i = 0; i < N / 13 * 13; i++) sum = sum * 31 + v[i]; }}',
            f'{{ static __int128 v[N]; static long double w[N];\n{p}\n{each} v[i] = (__int128)A[i] << 60 | i, w[i] = A[i] / {c}.0L;\n{each} sum = sum * 31 + (long)(v[i] >> 40) + (long)(w[i] * 1000); }}',
            f'{{ long h[61] = {{0}};\n#pragma omp parallel for {f if "static" in f else fixed[1]} reduction(+ : h)\n{each} h[(unsigned long)A[i] % 61] += i;\nfor (int i = 0; i < 61; i++) sum = sum * 31 + h[i]; }}',
            f'{{ long w = 0; short few = 0; unsigned char some = 255;\n{p} reduction(widest : w) reduction(+ : few) reduction(& : some)\n{each} {{ if (A[i] % 9973 > w) w = A[i] % 9973; few += i; some &= A[i] | {c}; }} sum = sum * 31 + w + few + some; }}',
            # memory of its own mapping, and frames further down
            f'{{ long *m = mmap(NULL, N * 8, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);\n{p}\n{each} m[i] = A[i] + {c};\n' + r.choice(['', 'mprotect(m, N * 8, PROT_READ);']) + f'\n{p}\n{each} A[i] = m[i] % 9001;\nmunmap(m, N * 8); }}',
            f'{{ long all[64] = {{0}}; deep({c % 5}, all); for (int i = 0; i < 64; i++) sum = sum * 31 + all[i]; }}',
            f'{{ time_t day = {c} * 86400L; struct tm *is = gmtime(&day);\n{p}\n{each} if (i == N / 2) is->tm_yday += A[i] % 100;\nsum = sum * 31 + is->tm_yday; }}',
            f'{{ omp_set_schedule(omp_sched_{r.choice(["static", "dynamic", "guided"])}, {c});\n#pragma omp parallel for schedule(runtime)\n{each} A[i] += i % {c}; }}',
            f'#pragma omp parallel\n{{ part(A, N, {c}); }}',
            f'{{ Some all = {{0}};\n{p} reduction(join : all)\n{each} if (A[i] % {c} == 0) {{ all.at = realloc(all.at, (all.n + 1) * 8); all.at[all.n++] = i; }}\nqsort(all.at, all.n, 8, up); for (int i = 0; i < all.n; i++) sum = sum * 31 + all.at[i]; free(all.at); }}',
            f'{{ long t = 0;\n#pragma omp parallel\n{{\n#pragma omp for reduction(+ : t) nowait {s}\n{each} t += A[i] % {c * 9};\n#pragma omp for nowait {r.choice(any_)}\n{each} C[i] = (C[i] + i) % 1000;\n}} sum = sum * 31 + t; }}',
            f'{{ static long last; long t = 0;\n#pragma omp parallel for {f} lastprivate(last) reduction(max : t)\n{each} {{ last = A[i] - i; if (last > t) t = last; }} sum = (sum * 31 + last) * 31 + t; }}',
            f'#pragma omp parallel\n{{\n#pragma omp single\nsum += fib({c + 8});\n#pragma omp sections nowait\n{{\n#pragma omp section\nA[1] += {c};\n#pragma omp section\nA[N / 2] -= {c};\n}} }}',
            f'{{ long turn = 0;\n#pragma omp parallel for ordered {s.replace("nonmonotonic : ", "")}\nfor (int i = 0; i < N / 4; i++) {{ long x = A[i] * {c};\n#pragma omp ordered\nturn = turn % 1000003 * 7 + x;\n}} sum = sum * 31 + turn; }}',
            f'#pragma omp parallel for collapse(2) {s}\nfor (int i = 0; i < 24; i++) for (int k = 0; k < i; k++) A[i * (i - 1) / 2 + k] += i * {c} - k;',
            f'{{ int n = N + {c}; double big[n]; long low = {c} - 3L * N;\n{p}\nfor (long i = 3L * n - 1; i >= 0; i -= 3) big[i / 3] = (i + low) * 0.25;\n{p}\n{each} B[i] += big[n - 1 - i]; }}',
            f'#pragma omp parallel\n{{ long mine[N];\n#pragma omp for {s}\n{each} A2[i] = A[i] + {c};\nfor (int i = 0; i < N; i++) mine[i] = A2[i] * 3;\n#pragma omp for\n{each} A[i] = mine[N - 1 - i] % 100003;\n}}',
            f'#pragma omp parallel\n{{ long *own = malloc(sizeof *own * 3000);\n#pragma omp for nowait {s}\n{each} {{ for (int k = 0; k < 40; k++) own[k * 70] = A[i] * k % {c * 101}; for (int k = 1; k < 40; k++) B[i] += own[k * 70]; }}\nfree(own); }}',
            f'{{ double complex z = 0; float least = 1e30f; int all = 1, any = 0;\n{p} reduction(+ : z) reduction(min : least) reduction(&& : all) reduction(|| : any)\n{each} {{ z += A[i] % 64 + (i % {c}) * I; if (A[i] % 1000 * 0.5f < least) least = A[i] % 1000 * 0.5f; all = all && A[i] >= 0; any = any || A[i] % 5003 == {c}; }}\nsum = sum * 31 + (long)creal(z) + (long)cimag(z) * 3 + (long)(least * 2) + all * 5 + any; }}',
            f'{{ void *m[N]; memset(m, 0, sizeof m);\n{p}\n{each} {{ size_t n = 1 + (unsigned long)A[i] % 5000; if (i % 3) {{ if (posix_memalign(&m[i], 64 << i % 7, n)) abort(); }} else m[i] = memalign(32, n); memset(m[i], i, n); }}\n{each} {{ size_t n = 1 + (unsigned long)A[i] % 5000; unsigned char *b = m[i]; sum = sum * 31 + b[0] + b[n / 2] + b[n - 1]; }}\n{p}\n{each} free(m[i]); }}',
            f'{p}\n{each} {{ jmp_buf up; int back = setjmp(up); if (back) A[i] += back; else A[i] += dig(up, A[i] % 30); }}',
            f'{p}\n{each} {{ char t[80], *end; snprintf(t, 80, "%.17g;%ld", B[i] / {c}, A[i]); double d = strtod(t, &end); B[i] += d; A[i] ^= strtol(end + 1, NULL, 10) % 255; }}',
            f'#pragma omp parallel for collapse(3) {s}\nfor (int i = 5; i >= 0; i--) for (unsigned char j = 0; j < 7; j++) for (long k = 40; k > 0; k -= 9) A[i * 40 + j * 5 + k / 9] += i * j + k * {c};',
            f'{{ long k = {c}; int was[8] = {{1, 2, 3, 4}};\n#pragma omp parallel for {f} firstprivate(was) lastprivate(k) if(N > {r.choice([1, 1000])})\nfor (unsigned long i = 0; i < N; i += 2) {{ was[i % 8]++; k = i + was[7] * 0; A[i] -= {c}; }} sum = sum * 31 + k; }}']))
    return HEAD % n + ''.join('\t' + line + '\n' for loop in loops for line in loop.split('\n')).replace('\t#', '#') + TAIL

CPP = '''#include <algorithm>
#include <atomic>
#include <cstdio>
#include <functional>
#include <map>
#include <memory>
#include <memory_resource>
#include <mutex>
#include <regex>
#include <set>
#include <sstream>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <vector>
enum { N = %d };
struct Shape { virtual long size() const = 0; virtual ~Shape() = default; long id = 0; };
struct Box : Shape { long a; explicit Box(long a) : a(a) {} long size() const override { return a * 3 + id; } };
struct Ball : Shape { std::string of; explicit Ball(long a) : of(std::to_string(a)) {} long size() const override { return of.size() * 7 + id; } };
#pragma omp declare reduction(join : std::vector<long> : omp_out.insert(omp_out.end(), omp_in.begin(), omp_in.end()))
#pragma omp declare reduction(join : std::map<long, long> : [](auto &to, auto &from) { for (auto &[k, v] : from) to[k] += v; }(omp_out, omp_in))
struct Grid { // regions in methods, which reach everything by this
	std::vector<double> of; double *raw = nullptr; explicit Grid(int n) : of(n) {} ~Grid() { delete[] raw; }
	template <class F> void each(F f) {
#pragma omp parallel for
		for (size_t i = 0; i < of.size(); i++) of[i] = f(i, of[i]);
	}
	double total() const { double t = 0;
#pragma omp parallel for schedule(static) reduction(+ : t)
		for (size_t i = 0; i < of.size(); i++) t += of[i]; // whole numbers, so that no order rounds differently
		return t; }
	void fresh() { delete[] raw; raw = new double[of.size()];
#pragma omp parallel for
		for (size_t i = 0; i < of.size(); i++) raw[i] = of[i] + 1;
#pragma omp parallel for
		for (size_t i = 0; i < of.size(); i++) of[i] += raw[(i * 7) %% of.size()]; }
};
struct Log { std::string of; Log() = default; Log(const Log &o) : of(o.of + "+") {} Log &operator=(const Log &o) { of = o.of + "="; return *this; } };
static long h(const std::string &s) { long n = 0; for (unsigned char c : s) n = n * 31 + c; return n; }
int main() {
	std::vector<long> a(N); std::vector<std::string> s(N); std::vector<std::vector<int>> v(N); std::vector<std::shared_ptr<Shape>> p(N); std::vector<std::unique_ptr<Shape>> u(N);
	unsigned long sum = 0;
	for (int i = 0; i < N; i++) a[i] = i * 7919L %% 10007, p[i] = std::make_shared<Box>(i);
'''
CPP_TAIL = '''	for (int i = 0; i < N; i++) { sum = (sum * 31 + a[i]) * 31 + h(s[i]) + p[i]->size() + (u[i] ? u[i]->size() : 0) + p[i].use_count(); for (int x : v[i]) sum = sum * 31 + x; }
	printf("%016lx\\n", sum);
}
'''
def program_cpp(number):
    r = random.Random(number); n = r.choice([300, 701, 1500, 4000]); loops = []
    any_ = ['', 'schedule(static)', 'schedule(static, 3)', 'schedule(dynamic, 1)', 'schedule(dynamic, 8)', 'schedule(dynamic, 32)', 'schedule(guided)']
    for _ in range(r.randint(2, 6)):
        c, p, each = r.randint(2, 9), '#pragma omp parallel for ' + r.choice(any_), 'for (int i = 0; i < N; i++)'
        loops.append(r.choice([
            f'{p}\n{each} s[i] += std::to_string(a[i] % {c * 100}) + (i % 5 ? "" : " and a longer text, that no string keeps in itself");',
            f'{p}\n{each} {{ v[i].push_back(i * {c}); for (int k = 0; k < i % 40; k++) v[i].push_back(k); std::sort(v[i].begin(), v[i].end()); }}',
            f'{p}\n{each} {{ std::ostringstream o; o << i << \'/\' << a[i] * 0.{c} << \' \' << std::hex << a[i]; s[i] = o.str(); }}',
            f'{p}\n{each} {{ if (i % 3) p[i] = std::make_shared<Ball>(a[i]); else p[i] = std::make_shared<Box>(i % {c}); p[i]->id = i; }}',
            f'{p}\n{each} {{ auto one = p[i / 7 * 7], two = one; a[i] += two->size() % {c}; }}',
            f'{{ std::vector<std::weak_ptr<Shape>> w(p.begin(), p.end());\n{p}\n{each} if (auto one = w[(i * {c}) % N].lock()) a[i] ^= one->size(); }}',
            f'{p}\n{each} u[i] = i % 2 ? std::unique_ptr<Shape>(new Box(i + {c})) : std::unique_ptr<Shape>(new Ball(i));',
            f'{p}\n{each} try {{ if (a[i] % {c} == 0) throw std::runtime_error("no " + std::to_string(i)); a[i] += 1; }} catch (const std::exception &e) {{ s[i] = e.what(); a[i] -= 5; }}',
            f'{{ std::map<long, long> m;\n{p} reduction(join : m)\n{each} m[a[i] % {c * 17}] += i;\nfor (auto &[k, x] : m) sum = (sum * 31 + k) * 31 + x; }}',
            f'{{ std::vector<long> m;\n{p} reduction(join : m)\n{each} if (a[i] % {c} == 0) m.push_back(i);\nstd::sort(m.begin(), m.end()); for (long x : m) sum = sum * 31 + x; }}',
            f'{{ std::mutex m; std::set<long> all;\n{p}\n{each} {{ std::lock_guard<std::mutex> l(m); all.insert(a[i] % {c * 23}); }}\nfor (long x : all) sum = sum * 31 + x; }}',
            f'{{ std::vector<std::atomic<int>> held(N / 2 + 1); std::vector<long> seat(N + 2);\n{p}\nfor (int i = 0; i < N / 2 * 2; i++) {{ int o = i % (N / 2); while (held[o].exchange(1)); if (!seat[(i + N / 2) % (N / 2 * 2)]) seat[i] = 1; held[o] = 0; }}\nfor (long x : seat) sum += x * {c}; }}',
            f'{{ std::atomic<long> all{{0}};\n{p}\n{each} all += a[i] % {c * 5};\nsum = sum * 31 + all; }}',
            f'{{ std::function<long(long)> f = [&](long x) {{ return x * {c} + a[0]; }};\n{p}\nfor (int i = 1; i < N; i++) a[i] = f(a[i]) % 100003; }}',
            f'{{ std::vector<std::unordered_map<std::string, long>> t(N / 50);\n{p}\nfor (int i = 0; i < N / 50; i++) for (int k = 0; k < 50; k++) t[i][std::to_string(a[i * 50 + k] % {c * 3})] += k;\nfor (auto &x : t) {{ long n = 0; for (auto &[k, y] : x) n += h(k) * y; sum = sum * 31 + n; }} }}',
            f'{{ Grid g(N); g.each([&](size_t i, double) {{ return double(a[i] % {c * 100}); }}); g.fresh(); g.each([](size_t i, double x) {{ return x + i % {c}; }}); sum = sum * 31 + (long)g.total(); }}',
            f'{{ Log first, last; first.of = "from"; std::vector<int> scratch({c});\n#pragma omp parallel for schedule(static) firstprivate(first, scratch) lastprivate(last)\n{each} {{ scratch[i % {c}] = i; last.of = first.of.substr(0, 4) + std::to_string(i + scratch[i % {c}]); s[i] = last.of; }}\nsum = sum * 31 + h(last.of); }}',
            f'#pragma omp parallel\n{{ std::vector<long> own; std::string text;\n#pragma omp for nowait schedule(dynamic, 4)\n{each} {{ own.assign(i % 300, i); text.clear(); for (long x : own) text += char(65 + x % 26); a[i] += h(text) % 1009; }} }}',
            f'{p}\n{each} try {{ try {{ if (i % {c}) throw i; a[i] ^= 1; }} catch (int x) {{ if (x % 2) throw; std::throw_with_nested(std::logic_error("odd " + std::to_string(x))); }} }} catch (int x) {{ a[i] += x; }} catch (const std::exception &e) {{ s[i] = e.what(); try {{ std::rethrow_if_nested(e); }} catch (int x) {{ a[i] -= x; }} }}',
            f'{{ const std::regex two("([0-9])([0-9])");\n{p}\nfor (int i = 0; i < 200; i++) s[i] = std::regex_replace(std::to_string(a[i]), two, "$2-$1"); }}',
            f'{p}\n{each} {{ std::byte room[512]; std::pmr::monotonic_buffer_resource pool(room, sizeof room); std::pmr::vector<long> own(&pool); for (int k = 0; k < i % 100; k++) own.push_back(a[i] + k); for (long x : own) a[i] = (a[i] + x) % 100003; }}',
            f'{{ struct alignas(128) Wide {{ long x[16]; }}; std::vector<Wide> w(N / 16 + 1); std::vector<bool> odd(N);\n{p}\nfor (int i = 0; i < N / 16; i++) for (int k = 0; k < 16; k++) w[i].x[k] = a[i * 16 + k] * {c};\n#pragma omp parallel for schedule(static, 64)\n{each} odd[i] = a[i] % 2;\nfor (auto &x : w) for (long y : x.x) sum = sum * 31 + y; for (bool x : odd) sum = sum * 31 + x; }}',
            f'{{ static long table[256]; static std::atomic<int> once{{0}};\n{p}\n{each} {{ static const std::string name = "made once"; a[i] += name.size() + table[i % 256]; }} }}']))
    return CPP % n + ''.join('\t' + line + '\n' for loop in loops for line in loop.split('\n')).replace('\t#', '#') + CPP_TAIL

for number in range(int(sys.argv[2]), int(sys.argv[2]) + int(sys.argv[3])):
    with open(f'{sys.argv[1]}/p{number}.' + ('c' if number % 3 else 'cpp'), 'w') as f: f.write(program(number) if number % 3 else program_cpp(number))

// Loops that write nothing and only sum, of each schedule: work done twice shows here and nowhere else.
#include <stdio.h>
int main(void) {
	long a = 0, b = 0, c = 0, d = 0, e = 0;
#pragma omp parallel for reduction(+ : a) schedule(static, 5)
	for (int i = 0; i < 10007; i++) a += i ^ 3;
#pragma omp parallel for reduction(+ : b) schedule(static)
	for (long i = 10007; i > 0; i -= 2) b += i ^ 5;
#pragma omp parallel for reduction(+ : c) schedule(dynamic, 3)
	for (unsigned i = 1; i < 10007; i += 4) c += i ^ 9;
#pragma omp parallel for reduction(+ : d) schedule(guided)
	for (unsigned long i = 0; i < 10007; i++) d += i ^ 17;
#pragma omp parallel for reduction(+ : e) schedule(static, 4)
	for (int i = 10007; i >= 0; i -= 3) e += i ^ 33;
	printf("%ld %ld %ld %ld %ld\n", a, b, c, d, e);
}

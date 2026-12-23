// Correct: 4096 (the sum over threads of a persistent counter). Tributary: 0. First region merges and forgets every thread's `mine`.
// The usual shape is `thread_local std::mt19937 gen` : each merged region starts again from the same state, in every copy.
#include <cstdio>
static thread_local long mine; static double a[4096];
int main() { long s = 0;
#pragma omp parallel for schedule(static)
	for (int i = 0; i < 4096; i++) { a[i] = i; mine++; }
#pragma omp parallel
	{
#pragma omp critical
	s += mine;
	}
	printf("%ld\n", s); }

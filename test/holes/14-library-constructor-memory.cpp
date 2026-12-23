// clang++ -fopenmp 14-library-constructor-memory.cpp -L. -ltable -Wl,-rpath,.     Correct: 4096. Tributary: 0.
#include <cstdio>
#include <vector>
extern std::vector<double> table;
int main() { double s = 0;
#pragma omp parallel for
	for (int i = 0; i < 4096; i++) table[i] = 1;
	for (double x : table) s += x;
	printf("%g\n", s); }

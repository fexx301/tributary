// Correct: 999 item999. Tributary: 999 and seven characters from the original's own stack. The same fault as 18, but silent.
#include <cstdio>
#include <string>
struct Best { double v = -1; std::string name; };
#pragma omp declare reduction(best : Best : omp_out = omp_in.v > omp_out.v ? omp_in : omp_out)
int main() { Best b;
#pragma omp parallel for reduction(best : b)
	for (int i = 0; i < 1000; i++) if (i > b.v) { b.v = i; b.name = "item" + std::to_string(i); }
	printf("%g %s\n", b.v, b.name.c_str()); }

// Memory from everywhere a program gets it: new, a vector, strdup, mmap, a static of a class. All of it has to come home.
#include <cstdio>
#include <cstring>
#include <map>
#include <string>
#include <sys/mman.h>
#include <vector>
struct Cell { static long total[64]; double v = 1; };
long Cell::total[64];
int main() {
	const int n = 4096;
	std::vector<double> v(n); Cell *cells = new Cell[n]; std::vector<std::string> names(n);
	char *text = strdup(std::string(n, '.').c_str());
	long *mapped = (long *)mmap(nullptr, n * 8, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
#pragma omp parallel for
	for (int i = 0; i < n; i++) {
		v[i] = i * 1.5; cells[i].v += i; mapped[i] = i ^ 7;
		names[i] = std::string(20 + i % 30, 'a' + i % 26); // allocated in a copy, for the original to keep
	}
#pragma omp parallel for schedule(static, 512)
	for (int i = 0; i < n; i++) text[i] = 'a' + i % 26;
#pragma omp parallel for
	for (int i = 0; i < 64; i++) Cell::total[i] = i;
	double s = 0; long h = 0;
	for (int i = 0; i < n; i++) { s += v[i] + cells[i].v; h = h * 31 + mapped[i] + text[i] + names[i][0] + (long)names[i].size(); }
	for (int i = 0; i < 64; i++) h += Cell::total[i];
	names[7] += "x"; std::map<std::string, int> m; for (auto &x : names) m[x]++;
	printf("%g %ld %zu\n", s, h, m.size());
	delete[] cells; free(text); munmap(mapped, n * 8);
}

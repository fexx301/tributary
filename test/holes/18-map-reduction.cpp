// Correct: 1000 499500. Tributary: walks off the end of the copy's map. std::map (list, set, a short std::string) holds a pointer into
// itself; translate() moves the object, the pointer still names the copy's stack.
#include <cstdio>
#include <map>
typedef std::map<int, long> M;
#pragma omp declare reduction(join : M : omp_out.insert(omp_in.begin(), omp_in.end()))
int main() { M m; long s = 0;
#pragma omp parallel for reduction(join : m)
	for (int i = 0; i < 1000; i++) m[i] = i;
	for (auto &x : m) s += x.second;
	printf("%zu %ld\n", m.size(), s); }

// What a loop collects in a vector, a list or a long text lies elsewhere in memory, and each thread throws its own away when all are added up. A
// copy sent it after that, with the first elements overwritten. Some of these take what they are given, others copy it, and one counts its owners.
// Correct: the same numbers each time, and no more memory in the end than for one round.
#include <algorithm>
#include <cstdio>
#include <list>
#include <memory>
#include <string>
#include <unordered_map>
#include <vector>
#pragma omp declare reduction(join : std::vector<long> : omp_out.insert(omp_out.end(), omp_in.begin(), omp_in.end()))
#pragma omp declare reduction(join : std::vector<std::string> : omp_out.insert(omp_out.end(), omp_in.begin(), omp_in.end()))
#pragma omp declare reduction(join : std::list<long> : omp_out.splice(omp_out.end(), omp_in))
#pragma omp declare reduction(join : std::vector<std::unique_ptr<long>> : omp_out.insert(omp_out.end(), std::make_move_iterator(omp_in.begin()), std::make_move_iterator(omp_in.end())))
#pragma omp declare reduction(join : std::vector<std::shared_ptr<long>> : omp_out.insert(omp_out.end(), omp_in.begin(), omp_in.end()))
#pragma omp declare reduction(join : std::unordered_map<long, long> : [](auto &to, auto &from) { for (auto &[k, v] : from) to[k] += v; }(omp_out, omp_in))
#pragma omp declare reduction(last : std::string : omp_out = std::max(omp_out, omp_in))
static long resident() { long all = 0, held = 0; FILE *f = fopen("/proc/self/statm", "r"); if (fscanf(f, "%ld %ld", &all, &held) != 2) held = 0; fclose(f); return held / 256; } // MiB
int main() {
	enum { N = 20000 };
	for (int round = 0; round < 3; round++) {
		std::vector<long> v; std::vector<std::string> t; std::list<long> l; std::string s; long sum = 0;
#pragma omp parallel for reduction(join : v)
		for (int i = 0; i < N; i++) if (i % 3 == round) v.push_back(i);
#pragma omp parallel for reduction(join : t)
		for (int i = 0; i < N / 10; i++) t.push_back("a text that is too long to lie in the string itself: " + std::to_string(i));
#pragma omp parallel for reduction(join : l)
		for (int i = 0; i < N / 10; i++) l.push_back(i * i);
#pragma omp parallel for reduction(last : s)
		for (int i = 0; i < N / 10; i++) s = std::max(s, "a text that is too long to lie in the string itself: " + std::to_string(i));
		std::vector<std::unique_ptr<long>> u; std::vector<std::shared_ptr<long>> p; std::unordered_map<long, long> m;
#pragma omp parallel for reduction(join : u)
		for (int i = 0; i < N / 10; i++) u.push_back(std::make_unique<long>(i));
#pragma omp parallel for reduction(join : p)
		for (int i = 0; i < N / 10; i++) p.push_back(std::make_shared<long>(i));
#pragma omp parallel for reduction(join : m)
		for (int i = 0; i < N / 10; i++) m[i % 777] += i;
		for (auto &x : u) sum += *x;
		for (auto &x : p) sum += *x * x.use_count();
		for (auto &[k, x] : m) sum += k * x;
		std::sort(v.begin(), v.end()); std::sort(t.begin(), t.end()); l.sort();
		for (long x : v) sum = sum % 1000003 * 31 + x;
		for (auto &x : t) for (char c : x) sum = sum % 1000003 * 31 + c;
		for (long x : l) sum = sum % 1000003 * 31 + x;
		printf("%zu %zu %zu %ld %s; ", v.size(), t.size(), l.size(), sum, s.c_str() + 40);
	}
	long before = resident();
	for (int round = 0; round < 60; round++) {
		std::vector<long> v;
#pragma omp parallel for reduction(join : v)
		for (int i = 0; i < 1000000; i++) v.push_back(i);
	}
	puts(resident() - before < 200 ? "and no more memory" : "and more and more memory");
}

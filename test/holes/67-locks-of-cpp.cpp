// The independent set of 62 again, with a lock of C++'s atomics in each vertex, and never more than two of them held
#include <atomic>
#include <cstdio>
#include <ctime>
#include <vector>
enum { N = 2000 };
struct Vertex { std::atomic<bool> held{false}; long in = 0; };
static void take(Vertex &v) { while (v.held.exchange(true, std::memory_order_acquire)); }
static void let(Vertex &v) { v.held.store(false, std::memory_order_release); }
int main() {
	std::vector<Vertex> g(N);
#pragma omp parallel for schedule(static)
	for (int v = 0; v < N; v++) {
		int w = (v + N / 2) % N, a = v < w ? v : w, b = v < w ? w : v; // its neighbour is half of them away
		if (v % 50 == 0) { timespec t{0, 2000000}; nanosleep(&t, nullptr); }
		take(g[a]); take(g[b]);
		if (!g[w].in) g[v].in = 1;
		let(g[b]); let(g[a]);
	}
	long both = 0, all = 0;
	for (int v = 0; v < N / 2; v++) both += g[v].in && g[v + N / 2].in, all += g[v].in + g[v + N / 2].in;
	printf("%ld in the set, %ld pairs of neighbours\n", all, both);
}

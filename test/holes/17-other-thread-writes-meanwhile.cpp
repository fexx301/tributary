// Correct: 1 (ready stays set). Tributary: 0. `ready` is set in the original by another thread while it waits; the copy's old page puts it back.
// One copy alone writes that page, so there is no conflict. Compile with -pthread.
#include <cstdio>
#include <thread>
#include <atomic>
#include <unistd.h>
alignas(4096) static struct { std::atomic<long> ready; double a[511]; } page; static double far_[4096];
int main() { std::thread t([] { usleep(200000); page.ready = 1; });
#pragma omp parallel for schedule(static)
	for (int i = 0; i < 512; i++) { usleep(5000); if (i < 100) page.a[i] = 1; else far_[i] = 1; }
	t.join(); printf("%ld\n", page.ready.load()); }

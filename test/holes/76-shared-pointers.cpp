// Takes and drops shared pointers of C++ in the loop, to objects that all of its iterations use, and to ones of its own. How many owners an object has
// is counted by an atomic, but no iteration goes by it. So this one is to be merged on x86-64: see counts_owners() in guest/atomics.h.
#include <cmath>
#include <cstdio>
#include <memory>
#include <vector>
struct Material { double shine; virtual ~Material() = default; };
struct Hit { std::shared_ptr<Material> of; double at = -1; };
static Hit nearest(const std::vector<std::shared_ptr<Material>> &all, int ray) {
	Hit hit;
	for (size_t k = 0; k < all.size(); k++) if (double at = std::fabs(std::sin(ray * (k + 1.0))); at > hit.at) hit.at = at, hit.of = all[k];
	return hit;
}
int main() {
	enum { N = 4096 };
	std::vector<std::shared_ptr<Material>> all; std::vector<std::weak_ptr<Material>> seen; std::vector<std::shared_ptr<double>> made(N / 64);
	for (int k = 0; k < 20; k++) all.push_back(std::make_shared<Material>()), all.back()->shine = k * .5, seen.push_back(all.back());
	std::vector<double> light(N);
#pragma omp parallel for schedule(dynamic, 16)
	for (int i = 0; i < N; i++) {
		Hit hit = nearest(all, i);
		if (auto again = seen[i % 20].lock()) light[i] = hit.of->shine + again->shine;
		auto own = std::make_shared<double>(light[i] * 2); auto two = own;
		light[i] += *two;
		if (i % 64 == 0) made[i / 64] = own;
	}
	double sum = 0; long owners = 0;
	for (double l : light) sum += l;
	for (auto &m : made) sum += *m, owners += m.use_count();
	for (auto &m : all) owners += m.use_count();
	printf("%.3f %ld\n", sum, owners);
}

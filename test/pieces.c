// A static loop that is alone in its region is dealt out in many pieces, each as to a thread more: so a server that is lost costs little, and one
// that is slow holds nobody up. Seen from inside, the iterations that find nobody before them count the pieces. It says so on standard error.
// The program looks whether OMP_NUM_THREADS is set, as G'MIC does. That tells it nothing, and must not change this.
#include <stdio.h>
#include <stdlib.h>
#include <time.h>
int main(void) {
	enum { N = 2000 };
	static int first[N]; static long x[N];
	int before = 0, pieces = 0; long sum = 0;
	if (!getenv("OMP_NUM_THREADS")) return 1;
#pragma omp parallel for firstprivate(before)
	for (int i = 0; i < N; i++) {
		nanosleep(&(struct timespec){0, 50000}, NULL);
		first[i] = !before++; x[i] = i;
	}
	for (int i = 0; i < N; i++) pieces += first[i], sum += x[i];
	fprintf(stderr, "in %d pieces\n", pieces);
	printf("%ld\n", sum);
}

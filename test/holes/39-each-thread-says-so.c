// Each thread says something outside the loop: as often as there are threads at home.
#include <stdio.h>
#include <string.h>
#include <unistd.h>
int main(void) {
	static double a[1000];
	char line[200]; int said = 0;
	FILE *kept = tmpfile();
	dup2(fileno(kept), 2);
#pragma omp parallel
	{
		fprintf(stderr, "start\n");
#pragma omp for nowait
		for (int i = 0; i < 1000; i++) a[i] = i;
	}
	rewind(kept);
	while (fgets(line, sizeof line, kept)) said += !strcmp(line, "start\n");
	printf("%d %g\n", said, a[999]);
}

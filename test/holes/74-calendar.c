// gmtime and ctime return a place in libc's own memory. A loop changes what is there, in one of its iterations: by a call, or by the pointer.
#include <stdio.h>
#include <string.h>
#include <time.h>
int main(void) {
	time_t first = 0;
	struct tm *day = gmtime(&first), *other = NULL;
	char *text = asctime(day);
#pragma omp parallel for schedule(static)
	for (int i = 0; i < 64; i++) {
		nanosleep(&(struct timespec){0, 1000000}, NULL);
		if (i == 1) memcpy(text, "Thursday", 8);
		if (i == 60) day->tm_year = 99;
	}
	printf("%d %.8s ", day->tm_year, text);
#pragma omp parallel for schedule(static)
	for (int i = 0; i < 64; i++) {
		nanosleep(&(struct timespec){0, 1000000}, NULL);
		time_t next = 86400;
		if (i == 60) other = gmtime(&next);
	}
	printf("%d %d\n", other->tm_mday, other->tm_year);
}

// clang -shared -fPIC -DLIB 15-dlopened-globals.c -o plug.so ; clang -fopenmp 15-dlopened-globals.c -ldl     Correct: 4096. Tributary: 0.
#ifdef LIB
long data[4096];
#else
#include <dlfcn.h>
#include <stdio.h>
int main(void) { long *d = dlsym(dlopen("./plug.so", RTLD_NOW), "data"), s = 0;
#pragma omp parallel for
	for (int i = 0; i < 4096; i++) d[i] = 1;
	for (int i = 0; i < 4096; i++) s += d[i];
	printf("%ld\n", s); }
#endif

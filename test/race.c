// an atomic histogram: the copies' counts cannot be merged by bytes
#include <stdio.h>
int main(){ static long h[16];
#pragma omp parallel for
 for(int i=0;i<100000;i++){
#pragma omp atomic
 h[(i*2654435761u)>>28]++;}
 for(int i=0;i<16;i++)printf("%ld ",h[i]);puts("");}

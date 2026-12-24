// Correct: 3.0 threads  (in a copy of a process, where libomp begins anew: 4.0)
#include <stdio.h>
#include <math.h>
#include <omp.h>
int main(int c,char**v){ static double a[4096]; static long t[4096]; long s=0; omp_set_num_threads(3);
#pragma omp parallel for
 for(int i=0;i<4096;i++){ double x=i; for(int k=0;k<4000;k++) x=sin(x)+i; a[i]=x; t[i]=omp_get_num_threads(); }
 for(int i=0;i<4096;i++) s+=t[i];
 printf("%.1f threads, %.6f\n",s/4096.,a[9]); }

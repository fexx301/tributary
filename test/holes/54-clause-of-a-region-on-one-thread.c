// Correct: 4.0 threads  (Tributary: 8.0, "merged")
// num_threads(8) with an if clause that says no is used up by its region, which libomp runs without a fork.
#include <stdio.h>
#include <math.h>
#include <omp.h>
int main(int c,char**v){ static double a[4096]; static long t[4096]; long s=0;
#pragma omp parallel for num_threads(8) if(c>1)
 for(int i=0;i<4096;i++) a[i]=i;
#pragma omp parallel for
 for(int i=0;i<4096;i++){ double x=i; for(int k=0;k<4000;k++) x=sin(x)+i; a[i]=x; t[i]=omp_get_num_threads(); }
 for(int i=0;i<4096;i++) s+=t[i];
 printf("%.1f threads, %.6f\n",s/4096.,a[9]); }

// neighbouring 4-byte numbers written by different copies: harmless, but shares a word at an odd split
#include <stdio.h>
int main(){ static int a[1001]; long s=0;
#pragma omp parallel for
 for(int i=0;i<1001;i++)a[i]=i*i;
 for(int i=0;i<1001;i++)s=s*7+a[i];printf("%ld\n",s);}

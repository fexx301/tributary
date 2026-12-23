// each iteration allocates its own linked list; the pointers go into a shared table
#include <stdio.h>
#include <stdlib.h>
typedef struct n{long v;struct n*next;}n;
int main(){ static n*t[2000];
#pragma omp parallel for schedule(dynamic)
 for(int i=0;i<2000;i++){n*h=0;for(int j=0;j<=i%97;j++){n*x=malloc(sizeof*x);x->v=(long)i*j;x->next=h;h=x;}t[i]=h;}
 long s=0,c=0;for(int i=0;i<2000;i++)for(n*x=t[i];x;x=x->next){s=s*31+x->v;c++;}printf("nodes %ld sum %ld\n",c,s);}

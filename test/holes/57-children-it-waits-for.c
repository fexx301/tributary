// Correct: ends with 12  (with processes for copies, the original also waited for the program's own children)
#include <stdio.h>
#include <stdlib.h>
#include <signal.h>
#include <unistd.h>
#include <math.h>
#include <errno.h>
#include <sys/wait.h>
static double A[4096]; static volatile sig_atomic_t dead;
static void h(int s){ dead++; }
static double r(int n){ double s=0;
#pragma omp parallel for
 for(int i=0;i<4096;i++){ double x=i; for(int k=0;k<n;k++) x=sin(x)+i; A[i]=x; }
 for(int i=0;i<4096;i++) s+=A[i]; return s; }
int main(void){ struct sigaction a={.sa_handler=h}; sigaction(SIGCHLD,&a,0); int p[2]; if(pipe(p)) return 1; pid_t k[3];
 for(int c=0;c<3;c++){ fflush(stdout); if(!(k[c]=fork())){ double x=r(1000*(c+1)); if(write(p[1],&x,8)!=8) _exit(1); _exit(c+3); } }
 double s=r(3000),x; for(int c=0;c<3;c++){ while(read(p[0],&x,8)!=8) if(errno!=EINTR) return 2; s+=x; }
 int st,sum=0; for(int c=0;c<3;c++){ while(waitpid(k[c],&st,0)<0) if(errno!=EINTR){ printf("lost child\n"); break; } sum+=WEXITSTATUS(st); }
 printf("%.6f %d\n",s+r(2000),sum); }

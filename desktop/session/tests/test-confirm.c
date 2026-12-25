#define _POSIX_C_SOURCE 200809L
#include "session-confirm.h"
#include <stdlib.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>
#include <fcntl.h>
#include <time.h>
#define CHECK(x) do { if (!(x)) { fprintf(stderr,"check failed at %d\n",__LINE__);return 1; } } while (0)
#define ID "fdba134f-f3d2-4450-8a28-e59120f05c0a"
#define FILEPATH "ming/tokens/" ID
#define REQUEST "{\"type\":\"shutdown\",\"token\":\"" ID "\"}"
int main(void)
{
    char dir[]="/tmp/ming-confirm-XXXXXX";
    CHECK(mkdtemp(dir) && chdir(dir)==0);
    CHECK(mkdir("ming",0700)==0 && mkdir("ming/tokens",0700)==0);
    CHECK(!ming_consume_confirmation(dir,"shutdown",REQUEST));
    int fd=open(FILEPATH,O_CREAT|O_EXCL|O_WRONLY,0600);
    CHECK(fd>=0 && close(fd)==0);
    CHECK(!ming_consume_confirmation(dir,"reboot",REQUEST));
    CHECK(!ming_consume_confirmation(dir,"shutdown",REQUEST "extra"));
    CHECK(chmod(FILEPATH,0644)==0 && !ming_consume_confirmation(dir,"shutdown",REQUEST));
    CHECK(chmod(FILEPATH,0600)==0 && ming_consume_confirmation(dir,"shutdown",REQUEST));
    CHECK(!ming_consume_confirmation(dir,"shutdown",REQUEST));
    fd=open(FILEPATH,O_CREAT|O_EXCL|O_WRONLY,0600);
    struct timespec times[2]={{0,0},{0,0}};
    CHECK(fd>=0 && futimens(fd,times)==0 && close(fd)==0);
    CHECK(!ming_consume_confirmation(dir,"shutdown",REQUEST));
    CHECK(symlink("absent",FILEPATH)==0 && !ming_consume_confirmation(dir,"shutdown",REQUEST));
    CHECK(unlink(FILEPATH)==0 && rmdir("ming/tokens")==0 && rmdir("ming")==0);
    CHECK(chdir("/")==0 && rmdir(dir)==0);
    return 0;
}

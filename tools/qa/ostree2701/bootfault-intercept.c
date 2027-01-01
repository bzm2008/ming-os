/* Isolated QA guest only: pause one exact libostree transaction boundary.
 * No package or operating system calls load this outside the KVM test. */
#define _GNU_SOURCE
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <errno.h>

static int wanted(int oldfd, const char *old, int newfd, const char *new)
{
    const char *stage = getenv("MING_QA_LOADER_CUT");
    if (stage == NULL || oldfd != newfd || strcmp(old, "loader.tmp") ||
        strcmp(new, "loader"))
        return 0;
    char proc[64], path[128];
    snprintf(proc, sizeof proc, "/proc/self/fd/%d", oldfd);
    ssize_t n = readlink(proc, path, sizeof path - 1);
    if (n < 0)
        return 0;
    path[n] = '\0';
    if (strcmp(path, "/target/boot"))
        return 0;
    if (!strcmp(stage, "pre"))
        return 1;
    if (!strcmp(stage, "post"))
        return 2;
    return 0;
}

static void witness(int when)
{
    const char *row = when == 1 ? "MING_QA_LOADER_CUT pre\n" : "MING_QA_LOADER_CUT post\n";
    if (write(STDOUT_FILENO, row, strlen(row)) != (ssize_t)strlen(row))
        _exit(125);
    for (;;)
        pause();
}

int renameat(int oldfd, const char *old, int newfd, const char *new)
{
    int (*real)(int, const char *, int, const char *) = dlsym(RTLD_NEXT, "renameat");
    if (real == NULL) {
        errno = ENOSYS;
        return -1;
    }
    int cut = wanted(oldfd, old, newfd, new);
    if (cut == 1)
        witness(cut);
    int rc = real(oldfd, old, newfd, new);
    if (cut == 2 && rc == 0)
        witness(cut);
    return rc;
}

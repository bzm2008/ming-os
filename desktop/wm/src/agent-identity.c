#define _POSIX_C_SOURCE 200809L
#include "agent-focus.h"

#include <fcntl.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>

/* Resolve both paths in the WM's mount namespace. A path string alone can
 * survive an upgrade/unlink, and a same-named user executable is not trusted.
 * Pin the proc directory while reading its owner and executable identity. */
bool ming_verified_agent_pid(pid_t pid)
{
    char path[64];
    struct stat proc, exe, installed;
    uid_t uid = getuid();
    if (uid == 0 || geteuid() != uid || pid <= 1) { return false; }
    int n = snprintf(path, sizeof(path), "/proc/%ld", (long)pid);
    if (n <= 0 || (size_t)n >= sizeof(path)) { return false; }
    int fd = open(path, O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC);
    if (fd < 0) { return false; }
    bool verified = fstat(fd, &proc) == 0 && proc.st_uid == uid &&
        fstatat(fd, "exe", &exe, 0) == 0 &&
        stat("/usr/bin/lxpolkit", &installed) == 0 &&
        S_ISREG(installed.st_mode) && installed.st_uid == 0 &&
        !(installed.st_mode & (S_IWGRP | S_IWOTH | S_ISUID | S_ISGID)) &&
        (installed.st_mode & (S_IXUSR | S_IXGRP | S_IXOTH)) &&
        installed.st_dev == exe.st_dev && installed.st_ino == exe.st_ino &&
        access("/usr/bin/lxpolkit", X_OK) == 0;
    close(fd);
    return verified;
}

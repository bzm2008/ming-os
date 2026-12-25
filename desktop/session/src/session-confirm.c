#define _POSIX_C_SOURCE 200809L
#include "session-confirm.h"
#include <fcntl.h>
#include <stdio.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

static int owned_dir(int parent, const char *name)
{
    int fd = openat(parent, name, O_RDONLY | O_CLOEXEC | O_DIRECTORY | O_NOFOLLOW);
    struct stat info;
    if (fd < 0)
        return -1;
    if (fstat(fd, &info) || info.st_uid != getuid() || (info.st_mode & 07777) != 0700) {
        close(fd);
        return -1;
    }
    return fd;
}

bool ming_consume_confirmation(const char *runtime, const char *method, const char *request)
{
    if (!runtime || *runtime != '/' || !method || !request)
        return false;
    if (strcmp(method, "logout") && strcmp(method, "shutdown") && strcmp(method, "reboot"))
        return false;
    char prefix[64], name[37];
    int prefix_len = snprintf(prefix, sizeof(prefix), "{\"type\":\"%s\",\"token\":\"", method);
    if (prefix_len < 0 || (size_t)prefix_len >= sizeof(prefix)
        || strncmp(request, prefix, (size_t)prefix_len) != 0)
        return false;
    const char *start = request + prefix_len;
    if (strlen(start) != 38 || strcmp(start + 36, "\"}"))
        return false;
    memcpy(name, start, 36);
    name[36] = 0;
    for (int i = 0; i < 36; i++) {
        if (i == 8 || i == 13 || i == 18 || i == 23) {
            if (name[i] != '-') return false;
        } else if (!strchr("0123456789abcdef", name[i])) {
            return false;
        }
    }
    if (name[14] != '4' || !strchr("89ab", name[19]))
        return false;
    int root = owned_dir(AT_FDCWD, runtime);
    if (root < 0) return false;
    int ming = owned_dir(root, "ming");
    close(root);
    if (ming < 0) return false;
    int tokens = owned_dir(ming, "tokens");
    close(ming);
    if (tokens < 0) return false;
    int file = openat(tokens, name, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    bool ok = false;
    if (file >= 0) {
        struct stat info, current;
        time_t now = time(NULL);
        if (!fstat(file, &info) && S_ISREG(info.st_mode)
            && info.st_uid == getuid() && (info.st_mode & 07777) == 0600
            && info.st_nlink == 1 && info.st_size == 0
            && !fstatat(tokens, name, &current, AT_SYMLINK_NOFOLLOW)
            && current.st_dev == info.st_dev && current.st_ino == info.st_ino
            && unlinkat(tokens, name, 0) == 0) {
            ok = now != (time_t)-1 && now >= info.st_mtime && difftime(now, info.st_mtime) < 60;
        }
        close(file);
    }
    close(tokens);
    return ok;
}

#define _POSIX_C_SOURCE 200809L
#include "session-input.h"

#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

int ming_input_accel_argv(const char *profile, const char *device_id,
                          char *argv[], size_t cap)
{
    if (profile == NULL || device_id == NULL || argv == NULL || cap < 8)
        return -1;
    if (strcmp(profile, "adaptive") != 0 && strcmp(profile, "flat") != 0)
        return -1;
    argv[0] = (char *)"xinput";
    argv[1] = (char *)"set-prop";
    argv[2] = (char *)device_id;
    argv[3] = (char *)"libinput Accel Profile Enabled";
    argv[4] = (char *)(strcmp(profile, "flat") == 0 ? "0" : "1");
    argv[5] = (char *)(strcmp(profile, "flat") == 0 ? "1" : "0");
    argv[6] = NULL;
    return 6;
}

int ming_input_apply_accel(const char *profile)
{
    char *argv[8];
    char *device_argv[] = { (char *)"xinput", (char *)"list", (char *)"--id-only", NULL };
    int pipefd[2];
    pid_t list_pid;
    if (ming_input_accel_argv(profile, "0", argv, 8) < 0)
        return -1;
    if (pipe(pipefd) != 0) {
        fprintf(stderr, "ming-session: accel profile skipped: pipe: %s\n", strerror(errno));
        return 0;
    }
    list_pid = fork();
    if (list_pid == 0) {
        dup2(pipefd[1], STDOUT_FILENO);
        close(pipefd[0]); close(pipefd[1]);
        execvp(device_argv[0], device_argv);
        _exit(127);
    }
    close(pipefd[1]);
    if (list_pid < 0) {
        close(pipefd[0]);
        fprintf(stderr, "ming-session: accel profile skipped: xinput unavailable\n");
        return 0;
    }
    char id[32] = "";
    ssize_t n = read(pipefd[0], id, sizeof(id) - 1);
    close(pipefd[0]);
    (void)waitpid(list_pid, NULL, 0);
    if (n <= 0) {
        fprintf(stderr, "ming-session: accel profile=%s skipped: no pointer device\n", profile);
        return 0;
    }
    id[n] = '\0';
    char *newline = strchr(id, '\n');
    if (newline != NULL) *newline = '\0';
    argv[2] = id;
    pid_t apply_pid = fork();
    if (apply_pid == 0) { execvp(argv[0], argv); _exit(127); }
    if (apply_pid < 0 || waitpid(apply_pid, NULL, 0) < 0) {
        fprintf(stderr, "ming-session: accel profile=%s failed to apply\n", profile);
        return 0;
    }
    return 0;
}

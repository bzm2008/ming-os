/*
 * Compile twice: a LightDM PAM selector and a non-setuid locker worker.
 * A method choice never authenticates anyone. Only a fresh, synchronous
 * libpam-fprintd transaction on the system bus can return success. The
 * LightDM user's normal account and session modules still run afterwards.
 */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <pwd.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <unistd.h>
#include <security/pam_appl.h>
#include <security/pam_ext.h>
#include <security/pam_modules.h>
#include <systemd/sd-login.h>

#define SERVICE "ming-fingerprint"
#define CONFIG "auth requisite pam_fprintd.so max-tries=1 timeout=10\naccount include common-account\n"
#define PROBE "/usr/local/bin/ming_fingerprint27.py"

static bool valid_config(void)
{
    int fd = open("/etc/pam.d/" SERVICE, O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0)
        return false;
    struct stat st;
    char buf[sizeof(CONFIG)];
    bool ok = fstat(fd, &st) == 0 && S_ISREG(st.st_mode) && !st.st_uid &&
              !(st.st_mode & 0022) && read(fd, buf, sizeof(buf)) == sizeof(buf)-1 &&
              memcmp(buf, CONFIG, sizeof(buf)-1) == 0;
    close(fd);
    return ok;
}

static bool probe(const char *user)
{
    pid_t pid = fork();
    if (pid == 0) {
        alarm(7);
        char *const env[] = {"PATH=/usr/bin:/bin", "LC_ALL=C", NULL};
        execle("/usr/bin/python3", "python3", "-IB", PROBE, user, (char *)NULL, env);
        _exit(1);
    }
    if (pid < 0)
        return false;
    int status;
    pid_t child;
    do {
        child = waitpid(pid, &status, 0);
    } while (child < 0 && errno == EINTR);
    return child == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0;
}

/* Require the same local foreground seat session on both sides of the
 * scan. No remote session, SSH shell, background seat or virtual greeter. */
static bool foreground(const char *session, uid_t uid)
{
    uid_t active;
    char *name = NULL, *type = NULL;
    bool ok = sd_seat_get_active("seat0", &name, &active) >= 0 && active == uid &&
              name && !strcmp(name, session) && sd_session_is_remote(name) == 0 &&
              sd_session_is_active(name) > 0 && sd_session_get_class(name, &type) >= 0 &&
              !strcmp(type, getuid() == 0 ? "greeter" : "user");
    free(type);
    free(name);
    return ok;
}

static int messages(int count, const struct pam_message **items,
                    struct pam_response **out, void *unused)
{
    (void)unused;
    if (count < 1 || !items || !out)
        return PAM_CONV_ERR;
    *out = NULL;
    for (int i = 0; i < count; ++i)
        if (!items[i] || (items[i]->msg_style != PAM_TEXT_INFO &&
                          items[i]->msg_style != PAM_ERROR_MSG))
            return PAM_CONV_ERR;
    *out = calloc((size_t)count, sizeof(**out));
    return *out ? PAM_SUCCESS : PAM_BUF_ERR;
}

static bool verify(const char *user, uid_t uid, const char *session)
{
    struct pam_conv conv = { messages, NULL };
    pam_handle_t *ph = NULL;
    if (!valid_config() || !foreground(session, uid) || !probe(user) ||
        pam_start(SERVICE, user, &conv, &ph) != PAM_SUCCESS)
        return false;
    int rc = pam_authenticate(ph, PAM_DISALLOW_NULL_AUTHTOK);
    if (rc == PAM_SUCCESS)
        rc = pam_acct_mgmt(ph, 0);
    const void *actual = NULL;
    bool ok = rc == PAM_SUCCESS && pam_get_item(ph, PAM_USER, &actual) == PAM_SUCCESS &&
              actual && !strcmp(user, actual);
    return pam_end(ph, rc) == PAM_SUCCESS && ok && probe(user) && foreground(session, uid);
}

#ifdef MING_GREETER_MODULE
static const char matched[] = "ming-fingerprint-matched";

PAM_EXTERN int pam_sm_authenticate(pam_handle_t *ph, int flags, int argc, const char **argv)
{
    (void)flags; (void)argc; (void)argv;
    const char *user = NULL;
    const void *svc = NULL, *remote = NULL;
    if (getuid() != 0 || geteuid() != 0 ||
        pam_get_item(ph, PAM_SERVICE, &svc) != PAM_SUCCESS || !svc || strcmp(svc, "lightdm") ||
        pam_get_item(ph, PAM_RHOST, &remote) != PAM_SUCCESS || (remote && *(const char *)remote) ||
        pam_get_user(ph, &user, NULL) != PAM_SUCCESS || !user || !*user ||
        getenv("DBUS_SYSTEM_BUS_ADDRESS") || getenv("DBUS_SYSTEM_BUS_PID") || !valid_config())
        return PAM_IGNORE;
    struct passwd *pw = getpwnam("lightdm");
    if (!pw || !pw->pw_uid)
        return PAM_IGNORE;
    uid_t uid = pw->pw_uid;
    char *session = NULL, *answer = NULL;
    bool ok = sd_seat_get_active("seat0", &session, NULL) >= 0 && session &&
              foreground(session, uid) && probe(user) &&
              pam_prompt(ph, PAM_PROMPT_ECHO_ON, &answer, "MING-FPRINT-METHOD-v1") == PAM_SUCCESS &&
              answer && !strcmp(answer, "fingerprint") && verify(user, uid, session);
    free(answer);
    free(session);
    /* Absence, cancellation, failed scan or any error uses the original
     * password stack. Success ends only the dedicated method substack. */
    return ok && pam_set_data(ph, matched, (void *)matched, NULL) == PAM_SUCCESS
        ? PAM_SUCCESS : PAM_IGNORE;
}

PAM_EXTERN int pam_sm_setcred(pam_handle_t *ph, int flags, int argc, const char **argv)
{
    (void)flags; (void)argc; (void)argv;
    const void *data = NULL;
    return pam_get_data(ph, matched, &data) == PAM_SUCCESS && data == matched
        ? PAM_SUCCESS : PAM_IGNORE;
}
#else
int main(int argc, char **argv)
{
    uid_t uid = getuid();
    if (argc != 2 || uid < 1000 || uid >= 60000 || uid != geteuid() ||
        prctl(PR_SET_PDEATHSIG, SIGKILL) || getppid() <= 1)
        return 1;
    alarm(25);
    struct passwd *pw = getpwuid(uid);
    if (!pw || !pw->pw_name)
        return 1;
    char *user = strdup(pw->pw_name), *session = NULL;
    bool ok = user && sd_pid_get_session(0, &session) >= 0 && session &&
              foreground(session, uid) && valid_config() &&
              ((!strcmp(argv[1], "probe") && probe(user)) ||
               (!strcmp(argv[1], "verify") && verify(user, uid, session)));
    free(session);
    free(user);
    return ok ? 0 : 1;
}
#endif

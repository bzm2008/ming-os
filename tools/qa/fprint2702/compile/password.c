/* Only synthetic input on stdin. Test actual PAM services without opening
 * a desktop, starting a login session or sending responses to arbitrary prompts. */
#include <security/pam_appl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

static int prompts;
static struct timespec start, first;
static int answer(int n, const struct pam_message **msg, struct pam_response **out, void *context)
{
    if (n < 1 || !msg || !out)
        return PAM_CONV_ERR;
    struct pam_response *values = calloc((size_t)n, sizeof(*values));
    if (!values)
        return PAM_BUF_ERR;
    for (int i = 0; i < n; i++) {
        if (msg[i]->msg_style == PAM_TEXT_INFO || msg[i]->msg_style == PAM_ERROR_MSG)
            continue;
        if (msg[i]->msg_style != PAM_PROMPT_ECHO_OFF || ++prompts != 1 ||
                !(values[i].resp = strdup(context))) {
            for (int j = 0; j < i; j++)
                free(values[j].resp);
            free(values);
            return PAM_CONV_ERR;
        }
        clock_gettime(CLOCK_MONOTONIC, &first);
    }
    *out = values;
    return PAM_SUCCESS;
}

int main(int argc, char **argv)
{
    char input[96];
    if (argc != 2 || (strcmp(argv[1], "lightdm") && strcmp(argv[1], "ming-lock")) ||
            !fgets(input, sizeof(input), stdin))
        return 2;
    input[strcspn(input, "\r\n")] = 0;
    struct pam_conv conv = { answer, input };
    pam_handle_t *ph = NULL;
    clock_gettime(CLOCK_MONOTONIC, &start);
    if (pam_start(argv[1], "fpfixture", &conv, &ph) != PAM_SUCCESS)
        return 3;
    int auth = pam_authenticate(ph, PAM_DISALLOW_NULL_AUTHTOK);
    explicit_bzero(input, sizeof(input));
    int account = auth == PAM_SUCCESS ? pam_acct_mgmt(ph, 0) : -1;
    int cred = account == PAM_SUCCESS ? pam_setcred(ph, PAM_ESTABLISH_CRED) : -1;
    const void *user = NULL;
    if (pam_get_item(ph, PAM_USER, &user) != PAM_SUCCESS || !user ||
            strcmp(user, "fpfixture") || pam_end(ph, auth) != PAM_SUCCESS)
        return 4;
    printf("%d %d %d %d %.3f\n", auth, account, cred, prompts,
           (first.tv_sec-start.tv_sec)*1000.0 + (first.tv_nsec-start.tv_nsec)/1e6);
    return 0;
}

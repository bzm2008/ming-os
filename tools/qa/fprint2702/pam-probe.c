/* Disposable-container PAM probe. No credentials are logged. */
#include <security/pam_appl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define FIXTURE_USER "ming-fprint-fixture"

static int conversation(int count, const struct pam_message **msg,
                        struct pam_response **response, void *data)
{
    if (count <= 0 || !msg || !response) {
        return PAM_CONV_ERR;
    }
    struct pam_response *answers = calloc((size_t)count, sizeof(*answers));
    if (!answers) {
        return PAM_BUF_ERR;
    }
    for (int i = 0; i < count; i++) {
        switch (msg[i]->msg_style) {
        case PAM_PROMPT_ECHO_OFF:
            answers[i].resp = strdup(data);
            break;
        case PAM_PROMPT_ECHO_ON:
            answers[i].resp = strdup(FIXTURE_USER);
            break;
        case PAM_ERROR_MSG:
        case PAM_TEXT_INFO:
            continue;
        default:
            goto error;
        }
        if (!answers[i].resp) {
            goto error;
        }
    }
    *response = answers;
    return PAM_SUCCESS;
error:
    for (int i = 0; i < count; i++) {
        free(answers[i].resp);
    }
    free(answers);
    return PAM_CONV_ERR;
}

int main(int argc, char **argv)
{
    if (argc != 4 || (strcmp(argv[2], "fingerprint") && strcmp(argv[2], "password"))) {
        return 2;
    }
    char answer[128] = "";
    if (fgets(answer, sizeof(answer), stdin)) {
        answer[strcspn(answer, "\r\n")] = '\0';
    }
    struct pam_conv conv = { conversation, answer };
    pam_handle_t *handle = NULL;
    int status = pam_start_confdir(argv[2], FIXTURE_USER, &conv, argv[1], &handle);
    if (status != PAM_SUCCESS) {
        printf("start=%d\n", status);
        return 3;
    }
    if (strcmp(argv[3], "local") != 0) {
        status = pam_set_item(handle, PAM_RHOST, "remote.invalid");
    }
    if (status == PAM_SUCCESS) {
        status = pam_authenticate(handle, PAM_DISALLOW_NULL_AUTHTOK);
    }
    int account = status == PAM_SUCCESS ? pam_acct_mgmt(handle, 0) : -1;
    printf("authenticate=%d account=%d\n", status, account);
    pam_end(handle, status);
    explicit_bzero(answer, sizeof(answer));
    return 0;
}

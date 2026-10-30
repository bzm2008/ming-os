#ifndef MING_GREETER_AUTO_LOGIN_H
#define MING_GREETER_AUTO_LOGIN_H

#include <stdbool.h>
#include <sys/types.h>

typedef enum {
    GREETER_AUTO_LOGIN_OFF = 0,
    GREETER_AUTO_LOGIN_ALLOWED,
    GREETER_AUTO_LOGIN_DENIED_OWNER,
    GREETER_AUTO_LOGIN_DENIED_USER,
} greeter_auto_login_result;

greeter_auto_login_result greeter_auto_login_decide(bool configured,
                                                     uid_t config_owner,
                                                     uid_t target_uid);

#endif

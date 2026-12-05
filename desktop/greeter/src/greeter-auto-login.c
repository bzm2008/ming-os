#include "greeter-auto-login.h"

greeter_auto_login_result greeter_auto_login_decide(bool configured,
                                                     uid_t config_owner,
                                                     uid_t target_uid)
{
    if (!configured)
        return GREETER_AUTO_LOGIN_OFF;
    if (config_owner != 0)
        return GREETER_AUTO_LOGIN_DENIED_OWNER;
    if (target_uid == (uid_t)-1)
        return GREETER_AUTO_LOGIN_DENIED_USER;
    return GREETER_AUTO_LOGIN_ALLOWED;
}

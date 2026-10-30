#include "../src/greeter-auto-login.h"
#include <assert.h>
#include <stdio.h>

int main(void)
{
    assert(greeter_auto_login_decide(false, 0, 1000) == GREETER_AUTO_LOGIN_OFF);
    assert(greeter_auto_login_decide(true, 1000, 1000) == GREETER_AUTO_LOGIN_DENIED_OWNER);
    assert(greeter_auto_login_decide(true, 0, (uid_t)-1) == GREETER_AUTO_LOGIN_DENIED_USER);
    assert(greeter_auto_login_decide(true, 0, 1000) == GREETER_AUTO_LOGIN_ALLOWED);
    puts("greeter-auto-login: PASS");
    return 0;
}

#ifndef MING_SESSION_CONFIRM_H
#define MING_SESSION_CONFIRM_H
#include <stdbool.h>
/* For authenticated managed shell peers only. No requests are dispatched here. */
bool ming_consume_confirmation(const char *runtime, const char *method, const char *request);
#endif

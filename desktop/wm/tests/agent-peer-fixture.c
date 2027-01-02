/* Only in the non-installed regression binary. The X server must still
 * attribute the actual client connection to this process's test parent. */
#include <stdbool.h>
#include <unistd.h>
#include <sys/types.h>

bool __wrap_ming_verified_agent_pid(pid_t pid)
{
    return pid == getppid();
}

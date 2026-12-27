/* Original, disposable QA runtime. It extracts a real appended SquashFS using
 * the guest's existing unsquashfs utility. This fixture exercises the AppImage
 * layout/launcher contract; it is not the upstream FUSE runtime. */
#define _XOPEN_SOURCE 700
#include <elf.h>
#include <errno.h>
#include <ftw.h>
#include <limits.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

static int child(char *const argv[]) {
    pid_t pid = fork();
    if (pid < 0) return 127;
    if (pid == 0) {
        execvp(argv[0], argv);
        _exit(127);
    }
    int status;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR) return 127;
    }
    return WIFEXITED(status) ? WEXITSTATUS(status) : 128;
}

static int remove_entry(const char *path, const struct stat *info, int flag, struct FTW *where) {
    (void)info; (void)flag; (void)where;
    return remove(path);
}

int main(int argc, char **argv) {
    char executable[PATH_MAX];
    ssize_t length = readlink("/proc/self/exe", executable, sizeof executable - 1);
    if (length < 0 || length >= (ssize_t)sizeof executable - 1) return 2;
    executable[length] = '\0';
    FILE *file = fopen(executable, "rb");
    if (!file) return 3;
    Elf64_Ehdr header;
    int valid = fread(&header, sizeof header, 1, file) == 1;
    if (!valid || header.e_ident[EI_CLASS] != ELFCLASS64 || !header.e_shnum) {
        fclose(file);
        return 4;
    }
    unsigned long long offset = header.e_shoff + (unsigned long long)header.e_shentsize * header.e_shnum;
    Elf64_Shdr section;
    valid = fseeko(file, (off_t)(offset - header.e_shentsize), SEEK_SET) == 0
            && fread(&section, sizeof section, 1, file) == 1;
    fclose(file);
    if (!valid) return 4;
    if (section.sh_offset + section.sh_size > offset) offset = section.sh_offset + section.sh_size;
    char offset_value[32];
    snprintf(offset_value, sizeof offset_value, "%llu", offset);

    char working[] = "/tmp/ming-appimage-qa.XXXXXX";
    if (!mkdtemp(working)) return 5;
    char destination[PATH_MAX], app_run[PATH_MAX];
    snprintf(destination, sizeof destination, "%s/extracted", working);
    snprintf(app_run, sizeof app_run, "%s/extracted/AppRun", working);
    char *extract[] = {"unsquashfs", "-no-progress", "-processors", "1", "-o", offset_value,
                       "-d", destination, executable, NULL};
    int result = child(extract);
    if (!result) {
        int fallback = argc > 1 && strcmp(argv[1], "--appimage-extract-and-run") == 0;
        int first = fallback ? 2 : 1;
        setenv("MING_QA_RUNTIME_MODE", fallback ? "extract-and-run" : "direct", 1);
        char **arguments = calloc((size_t)(argc - first + 2), sizeof(char *));
        if (!arguments) result = 6;
        else {
            arguments[0] = app_run;
            for (int index = first; index < argc; index++) arguments[index - first + 1] = argv[index];
            result = child(arguments);
            free(arguments);
        }
    }
    if (nftw(working, remove_entry, 16, FTW_DEPTH | FTW_PHYS) != 0 && result == 0) result = 7;
    return result;
}

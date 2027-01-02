// The smallest program that speaks the v3 stage protocol, to see that a compiled executable starts under the stage
// sandbox, reads stdin and writes stdout. It recognizes nothing: one row spans the audio. It depends on libc alone.
//
//   trivial_stage_engine --probe-sandbox <operation> <target> ...
//
// instead tries each operation and prints the JSON array of their errno values (0 for success), which shows what the
// sandbox it runs under lets an engine reach. Operations: read <file>, list <folder>, write <file>,
// connect <port> and send <port> (TCP and UDP to 127.0.0.1), modify <file> (open an existing file for writing and
// change nothing) and exec <program> (spawn it and wait for a clean exit).

#include <arpa/inet.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <spawn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <unistd.h>

// posix_spawn returns its error number. A program that starts and then fails is -1, which is not a refusal.
static int spawn(const char *program) {
    char *const arguments[] = {(char *)program, NULL};
    char *const environment[] = {NULL};
    pid_t child;
    int status = 0;
    const int error = posix_spawn(&child, program, NULL, NULL, arguments, environment);
    if (error) return error;
    if (waitpid(child, &status, 0) != child) return errno ? errno : -1;
    return WIFEXITED(status) && WEXITSTATUS(status) == 0 ? 0 : -1;
}

static int attempt(const char *operation, const char *target) {
    int result = 0;
    errno = 0;
    if (strcmp(operation, "list") == 0) {
        DIR *folder = opendir(target);
        if (!folder) return errno;
        errno = 0;
        if (!readdir(folder)) result = errno ? errno : -1;
        closedir(folder);
        return result;
    }
    if (strcmp(operation, "exec") == 0) return spawn(target);
    int fd = -1;
    char byte = 'x';
    if (strcmp(operation, "read") == 0) {
        fd = open(target, O_RDONLY);
        if (fd < 0 || read(fd, &byte, 1) != 1) result = errno ? errno : -1;
    } else if (strcmp(operation, "write") == 0) {
        fd = open(target, O_WRONLY | O_CREAT, 0600);
        if (fd < 0 || write(fd, &byte, 1) != 1) result = errno ? errno : -1;
    } else if (strcmp(operation, "modify") == 0) {
        fd = open(target, O_WRONLY);
        if (fd < 0) result = errno ? errno : -1;
    } else if (strcmp(operation, "connect") == 0 || strcmp(operation, "send") == 0) {
        struct sockaddr_in address = {0};
        address.sin_family = AF_INET;
        address.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
        address.sin_port = htons((unsigned short)atoi(target));
        const int stream = operation[0] == 'c';
        fd = socket(AF_INET, stream ? SOCK_STREAM : SOCK_DGRAM, 0);
        if (fd < 0 || (stream ? connect(fd, (struct sockaddr *)&address, sizeof address) != 0
                              : sendto(fd, &byte, 1, 0, (struct sockaddr *)&address, sizeof address) != 1)) {
            result = errno ? errno : -1;
        }
    } else {
        result = -1;
    }
    if (fd >= 0) close(fd);
    return result;
}

static int probe(int count, char **pairs) {
    putchar('[');
    for (int i = 0; i + 1 < count; i += 2) printf("%s%d", i ? "," : "", attempt(pairs[i], pairs[i + 1]));
    puts("]");
    return fflush(stdout) == 0 ? 0 : 1;
}

int main(int argc, char **argv) {
    if (argc > 1 && strcmp(argv[1], "--probe-sandbox") == 0) return probe(argc - 2, argv + 2);

    static char header[64 * 1024];
    static unsigned char block[64 * 1024];
    unsigned long long bytes = 0;
    size_t read;

    if (!fgets(header, sizeof header, stdin) || strcmp(header, "MCSAUDIO3\n") != 0) {
        fputs("trivial_stage_engine: no magic line\n", stderr);
        return 1;
    }
    if (!fgets(header, sizeof header, stdin) || !strchr(header, '\n')) {
        fputs("trivial_stage_engine: no header line\n", stderr);
        return 1;
    }
    while ((read = fread(block, 1, sizeof block, stdin)) > 0) bytes += read;
    if (ferror(stdin) || bytes == 0 || bytes % 2 != 0) {
        fputs("trivial_stage_engine: bad audio\n", stderr);
        return 1;
    }
    printf("[{\"n\":0,\"start_sample\":0,\"end_sample\":%llu,\"text\":\"合成\"}]\n", bytes / 2);
    return fflush(stdout) == 0 ? 0 : 1;
}

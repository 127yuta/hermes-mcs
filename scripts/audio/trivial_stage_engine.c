// The smallest program that speaks the v3 stage protocol, to see that a compiled executable starts under the stage
// sandbox, reads stdin and writes stdout. It ignores its arguments and recognizes nothing: one row spans the audio.
// It depends on libc alone.

#include <stdio.h>
#include <string.h>

int main(void) {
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

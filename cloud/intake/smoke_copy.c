/* Infrastructure control: byte-for-byte split archive, no external program or model. */
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static int absent(const char *path) {
    FILE *file = fopen(path, "rb");
    if (file == NULL) return errno == ENOENT;
    fclose(file);
    return 0;
}

int main(int argc, char **argv) {
    const int encode = argc == 4 && strcmp(argv[1], "-e") == 0 &&
        strcmp(argv[2], "enwik9") == 0 && strcmp(argv[3], "enwik9.comp") == 0;
    const char *marker = "/tmp/hutter-smoke-encoding";
    unsigned char buffer[65536];
    size_t n;
    if (!encode && argc != 1) return 2;
    if (encode) {
        FILE *tmp = fopen(marker, "wx");
        if (tmp == NULL || fclose(tmp) != 0) return 3;
    } else if (!absent("enwik9") || !absent(marker)) {
        return 4;
    }
    FILE *input = fopen(encode ? "enwik9" : "archive9.bhm", "rb");
    FILE *output = fopen(encode ? "archive9.bhm" : "enwik9_uncompressed", "wb");
    if (input == NULL || output == NULL) return 5;
    while ((n = fread(buffer, 1, sizeof buffer, input)) > 0) {
        if (fwrite(buffer, 1, n, output) != n) return 6;
    }
    return ferror(input) || fclose(input) != 0 || fclose(output) != 0;
}

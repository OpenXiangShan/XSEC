#include "user.h"

int main(void) {
    char buf[64];
    const char msg[] = "updated through fs write\n";
    int fd = open("/fsfiles/nested/write.txt", O_RDONLY);

    if (fd < 0) {
        fail("fspersistcheck", "open persisted file");
    }
    memset(buf, 0, sizeof(buf));
    if (read(fd, buf, sizeof(msg) - 1) != (int)sizeof(msg) - 1) {
        fail("fspersistcheck", "read persisted file");
    }
    if (close(fd) < 0) {
        fail("fspersistcheck", "close persisted file");
    }
    if (strcmp(buf, msg) != 0) {
        fail("fspersistcheck", "persisted contents");
    }

    pass("fspersistcheck");
    return 0;
}

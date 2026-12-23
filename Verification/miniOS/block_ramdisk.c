#include "inc/buf.h"
#include "inc/fs.h"
#include "inc/type.h"

#if defined(PLATFORM_QEMU) || defined(PLATFORM_SPIKE)
#error "QEMU and Spike must use real block-device image backends, not block_ramdisk.c"
#endif

extern char _binary_build_fs_img_start[];
extern char _binary_build_fs_img_end[];

void bread(uint dev, uint blockno, struct buf* b) {
    (void)dev;
    char* start = _binary_build_fs_img_start;
    char* end = _binary_build_fs_img_end;
    uint64 off = (uint64)blockno * MINIOS_BSIZE;

    if (start + off + MINIOS_BSIZE > end) {
        panic("[block] ramdisk read out of range");
    }

    memmove(b->data, start + off, MINIOS_BSIZE);
}

void bwrite(uint dev, uint blockno, struct buf* b) {
    (void)dev;
    char* start = _binary_build_fs_img_start;
    char* end = _binary_build_fs_img_end;
    uint64 off = (uint64)blockno * MINIOS_BSIZE;

    if (start + off + MINIOS_BSIZE > end) {
        panic("[block] ramdisk write out of range");
    }

    memmove(start + off, b->data, MINIOS_BSIZE);
}

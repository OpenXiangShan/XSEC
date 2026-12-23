// Block buffer interface used by the filesystem.

#ifndef MINIOS_BUF_H_
#define MINIOS_BUF_H_

#include "fs.h"
#include "type.h"

struct buf {
    uchar data[MINIOS_BSIZE];
};

void bread(uint dev, uint blockno, struct buf* b);
void bwrite(uint dev, uint blockno, struct buf* b);

#endif  // MINIOS_BUF_H_

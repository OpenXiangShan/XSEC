#include "user.h"

int strlen(const char* s) {
    int n = 0;
    while (s[n] != '\0') {
        n++;
    }
    return n;
}

int strcmp(const char* a, const char* b) {
    while (*a != '\0' && *a == *b) {
        a++;
        b++;
    }
    return (unsigned char)*a - (unsigned char)*b;
}

void* memset(void* dst, int c, unsigned long n) {
    unsigned char* p = (unsigned char*)dst;
    while (n-- > 0) {
        *p++ = (unsigned char)c;
    }
    return dst;
}

void* memmove(void* dst, const void* src, unsigned long n) {
    unsigned char* d = (unsigned char*)dst;
    const unsigned char* s = (const unsigned char*)src;

    if (s < d && s + n > d) {
        s += n;
        d += n;
        while (n-- > 0) {
            *--d = *--s;
        }
    } else {
        while (n-- > 0) {
            *d++ = *s++;
        }
    }
    return dst;
}

struct block {
    unsigned long size;
    int free;
    struct block* next;
};

static struct block heap_sentinel = {0, 1, 0};

static unsigned long align16(unsigned long n) {
    return (n + 15UL) & ~15UL;
}

static struct block* find_block(unsigned long size) {
    struct block* b = heap_sentinel.next;
    while (b != 0) {
        if (b->free && b->size >= size) {
            return b;
        }
        b = b->next;
    }
    return 0;
}

static void split_block(struct block* b, unsigned long size) {
    if (b->size >= size + sizeof(struct block) + 16) {
        struct block* next = (struct block*)((char*)(b + 1) + size);
        next->size = b->size - size - sizeof(struct block);
        next->free = 1;
        next->next = b->next;
        b->size = size;
        b->next = next;
    }
}

void* malloc(unsigned long n) {
    struct block* b;
    struct block* tail;

    if (n == 0) {
        return 0;
    }
    n = align16(n);

    b = find_block(n);
    if (b != 0) {
        b->free = 0;
        split_block(b, n);
        return b + 1;
    }

    unsigned long request = sizeof(struct block) + n;
    if (request > 0x7fffffffUL) {
        return 0;
    }
    void* p = sbrk((int)request);
    if (p == (void*)-1) {
        return 0;
    }
    b = (struct block*)p;
    b->size = n;
    b->free = 0;
    b->next = 0;

    if (heap_sentinel.next == 0) {
        heap_sentinel.next = b;
    } else {
        tail = heap_sentinel.next;
        while (tail->next != 0) {
            tail = tail->next;
        }
        tail->next = b;
    }
    return b + 1;
}

void free(void* ptr) {
    if (ptr == 0) {
        return;
    }
    ((struct block*)ptr - 1)->free = 1;
}

void* calloc(unsigned long nmemb, unsigned long size) {
    if (size != 0 && nmemb > (~0UL / size)) {
        return 0;
    }
    unsigned long n = nmemb * size;
    void* p = malloc(n);
    if (p != 0) {
        memset(p, 0, n);
    }
    return p;
}

void* realloc(void* ptr, unsigned long size) {
    if (ptr == 0) {
        return malloc(size);
    }
    if (size == 0) {
        free(ptr);
        return 0;
    }

    struct block* b = (struct block*)ptr - 1;
    size = align16(size);
    if (b->size >= size) {
        split_block(b, size);
        return ptr;
    }

    void* np = malloc(size);
    if (np == 0) {
        return 0;
    }
    memmove(np, ptr, b->size);
    free(ptr);
    return np;
}

#include "user.h"

#define BIG 9000
#define WRITERS 4
#define PER_WRITER 1200

static void expect(int cond, const char* msg) {
    if (!cond) {
        fail("pipetest", msg);
    }
}

static char seq_byte(int i) {
    return (char)('a' + (i % 26));
}

static void basic_pipe(void) {
    int fds[2];
    char buf[32];
    int n;

    expect(pipe(fds) == 0, "pipe basic");
    expect(write(fds[0], "x", 1) == -1, "write read end");
    expect(read(fds[1], buf, 1) == -1, "read write end");
    expect(write(fds[1], "hello", 5) == 5, "basic write");
    n = read(fds[0], buf, sizeof(buf));
    expect(n == 5, "basic read count");
    buf[n] = 0;
    expect(strcmp(buf, "hello") == 0, "basic read data");
    expect(close(fds[1]) == 0, "basic close writer");
    expect(read(fds[0], buf, sizeof(buf)) == 0, "basic eof");
    expect(close(fds[0]) == 0, "basic close reader");
}

static void dup_pipe(void) {
    int fds[2];
    int wdup;
    char buf[8];

    expect(pipe(fds) == 0, "pipe dup");
    wdup = dup(fds[1]);
    expect(wdup >= 0, "dup writer");
    expect(close(fds[1]) == 0, "close original writer");
    expect(write(wdup, "abc", 3) == 3, "dup write");
    expect(close(wdup) == 0, "close dup writer");
    expect(read(fds[0], buf, 3) == 3, "dup read");
    expect(buf[0] == 'a' && buf[1] == 'b' && buf[2] == 'c', "dup data");
    expect(read(fds[0], buf, 1) == 0, "dup eof after all writers");
    expect(close(fds[0]) == 0, "close dup reader");
}

static void large_transfer(void) {
    int fds[2];
    int pid;
    int status = 0;
    int total = 0;
    char buf[257];

    expect(pipe(fds) == 0, "pipe large");
    pid = fork();
    expect(pid >= 0, "large fork");
    if (pid == 0) {
        expect(close(fds[0]) == 0, "large child close read");
        for (int i = 0; i < BIG; i = i + 1) {
            char ch = seq_byte(i);
            if (write(fds[1], &ch, 1) != 1) {
                exit(21);
            }
        }
        expect(close(fds[1]) == 0, "large child close write");
        exit(77);
    }

    expect(close(fds[1]) == 0, "large parent close write");
    for (;;) {
        int n = read(fds[0], buf, sizeof(buf));
        expect(n >= 0, "large read");
        if (n == 0) {
            break;
        }
        for (int i = 0; i < n; i = i + 1) {
            expect(buf[i] == seq_byte(total + i), "large data");
        }
        total = total + n;
    }
    expect(total == BIG, "large total");
    expect(close(fds[0]) == 0, "large close read");
    expect(wait(&status) == pid, "large wait");
    expect(status == 77, "large child status");
}

static void multi_writer(void) {
    int fds[2];
    int pids[WRITERS];
    int counts[WRITERS];
    int total = 0;
    int status = 0;
    char buf[113];

    expect(pipe(fds) == 0, "pipe multi");
    for (int i = 0; i < WRITERS; i = i + 1) {
        counts[i] = 0;
        pids[i] = fork();
        expect(pids[i] >= 0, "multi fork");
        if (pids[i] == 0) {
            char ch = (char)('0' + i);
            expect(close(fds[0]) == 0, "multi child close read");
            for (int j = 0; j < PER_WRITER; j = j + 1) {
                if (write(fds[1], &ch, 1) != 1) {
                    exit(31);
                }
            }
            expect(close(fds[1]) == 0, "multi child close write");
            exit(80 + i);
        }
    }

    expect(close(fds[1]) == 0, "multi parent close write");
    for (;;) {
        int n = read(fds[0], buf, sizeof(buf));
        expect(n >= 0, "multi read");
        if (n == 0) {
            break;
        }
        for (int i = 0; i < n; i = i + 1) {
            int id = buf[i] - '0';
            expect(id >= 0 && id < WRITERS, "multi byte");
            counts[id] = counts[id] + 1;
        }
        total = total + n;
    }
    expect(total == WRITERS * PER_WRITER, "multi total");
    for (int i = 0; i < WRITERS; i = i + 1) {
        expect(counts[i] == PER_WRITER, "multi count");
    }
    expect(close(fds[0]) == 0, "multi close read");

    for (int done = 0; done < WRITERS; done = done + 1) {
        int pid = wait(&status);
        int matched = 0;

        expect(pid > 0, "multi wait");
        for (int i = 0; i < WRITERS; i = i + 1) {
            if (pid == pids[i]) {
                matched = 1;
                expect(status == 80 + i, "multi status");
            }
        }
        expect(matched, "multi unknown pid");
    }
}

static void broken_pipe(void) {
    int fds[2];
    char ch = 'z';

    expect(pipe(fds) == 0, "pipe broken");
    expect(close(fds[0]) == 0, "broken close read");
    expect(write(fds[1], &ch, 1) == -1, "broken write");
    expect(close(fds[1]) == 0, "broken close write");
}

int main(void) {
    basic_pipe();
    dup_pipe();
    large_transfer();
    multi_writer();
    broken_pipe();
    pass("pipetest");
    return 0;
}

#include "user.h"

#define STREAMS 5
#define STREAM_BYTES 180000
#define PINGPONG_ROUNDS 3500
#define REOPEN_ROUNDS 40
#define BURST_BYTES 260000

static void expect(int cond, const char* msg) {
    if (!cond) {
        fail("pipestress", msg);
    }
}

static char pattern(int stream, int off) {
    return (char)((stream * 37 + off * 13 + (off >> 4)) & 0x7f);
}

static void stream_child(int stream, int rfd, int wfd) {
    char buf[97];
    int sent = 0;

    expect(close(rfd) == 0, "stream child close read");
    while (sent < STREAM_BYTES) {
        int n = STREAM_BYTES - sent;
        if (n > (int)sizeof(buf)) {
            n = sizeof(buf);
        }
        for (int i = 0; i < n; i = i + 1) {
            buf[i] = pattern(stream, sent + i);
        }
        if (write(wfd, buf, n) != n) {
            exit(20 + stream);
        }
        sent = sent + n;
    }
    expect(close(wfd) == 0, "stream child close write");
    exit(60 + stream);
}

static void stream_fanout(void) {
    int fds[STREAMS][2];
    int pids[STREAMS];
    int done[STREAMS];
    int totals[STREAMS];
    int status = 0;
    char buf[STREAMS][83];

    printf("pipestress: stream fanout %d streams x %d bytes\n", STREAMS, STREAM_BYTES);
    for (int i = 0; i < STREAMS; i = i + 1) {
        expect(pipe(fds[i]) == 0, "stream pipe");
        pids[i] = fork();
        expect(pids[i] >= 0, "stream fork");
        if (pids[i] == 0) {
            stream_child(i, fds[i][0], fds[i][1]);
        }
        expect(close(fds[i][1]) == 0, "stream parent close write");
        done[i] = 0;
        totals[i] = 0;
    }

    for (;;) {
        int active = 0;

        for (int s = 0; s < STREAMS; s = s + 1) {
            if (done[s]) {
                continue;
            }
            active = active + 1;
            int n = read(fds[s][0], buf[s], sizeof(buf[s]));
            expect(n >= 0, "stream read");
            if (n == 0) {
                done[s] = 1;
                expect(totals[s] == STREAM_BYTES, "stream total");
                expect(close(fds[s][0]) == 0, "stream close read");
                continue;
            }
            for (int i = 0; i < n; i = i + 1) {
                expect(buf[s][i] == pattern(s, totals[s] + i), "stream data");
            }
            totals[s] = totals[s] + n;
        }
        if (active == 0) {
            break;
        }
    }

    for (int i = 0; i < STREAMS; i = i + 1) {
        expect(wait(&status) == pids[i], "stream wait order");
        expect(status == 60 + i, "stream status");
    }
}

static void pingpong(void) {
    int a[2];
    int b[2];
    int pid;
    int status = 0;
    int msg[2];

    printf("pipestress: pingpong %d rounds\n", PINGPONG_ROUNDS);
    expect(pipe(a) == 0, "ping pipe a");
    expect(pipe(b) == 0, "ping pipe b");
    pid = fork();
    expect(pid >= 0, "ping fork");
    if (pid == 0) {
        expect(close(a[1]) == 0, "ping child close a write");
        expect(close(b[0]) == 0, "ping child close b read");
        for (int i = 0; i < PINGPONG_ROUNDS; i = i + 1) {
            if (read(a[0], msg, sizeof(msg)) != (int)sizeof(msg)) {
                exit(31);
            }
            if (msg[0] != i || msg[1] != (i ^ 0x55aa)) {
                exit(32);
            }
            msg[0] = i + 1;
            msg[1] = msg[0] ^ 0xaa55;
            if (write(b[1], msg, sizeof(msg)) != (int)sizeof(msg)) {
                exit(33);
            }
        }
        expect(close(a[0]) == 0, "ping child close a read");
        expect(close(b[1]) == 0, "ping child close b write");
        exit(90);
    }

    expect(close(a[0]) == 0, "ping parent close a read");
    expect(close(b[1]) == 0, "ping parent close b write");
    for (int i = 0; i < PINGPONG_ROUNDS; i = i + 1) {
        msg[0] = i;
        msg[1] = i ^ 0x55aa;
        expect(write(a[1], msg, sizeof(msg)) == (int)sizeof(msg), "ping write");
        expect(read(b[0], msg, sizeof(msg)) == (int)sizeof(msg), "ping read");
        expect(msg[0] == i + 1 && msg[1] == ((i + 1) ^ 0xaa55), "ping data");
    }
    expect(close(a[1]) == 0, "ping parent close a write");
    expect(close(b[0]) == 0, "ping parent close b read");
    expect(wait(&status) == pid, "ping wait");
    expect(status == 90, "ping status");
}

static void burst_child(int rfd, int wfd) {
    char buf[401];
    int sent = 0;

    expect(close(rfd) == 0, "burst child close read");
    while (sent < BURST_BYTES) {
        int n = BURST_BYTES - sent;
        if (n > (int)sizeof(buf)) {
            n = sizeof(buf);
        }
        for (int i = 0; i < n; i = i + 1) {
            buf[i] = pattern(9, sent + i);
        }
        if (write(wfd, buf, n) != n) {
            exit(41);
        }
        sent = sent + n;
    }
    expect(close(wfd) == 0, "burst child close write");
    exit(91);
}

static void burst_transfer(void) {
    int fds[2];
    int pid;
    int status = 0;
    int total = 0;
    char buf[317];

    printf("pipestress: burst transfer %d bytes\n", BURST_BYTES);
    expect(pipe(fds) == 0, "burst pipe");
    pid = fork();
    expect(pid >= 0, "burst fork");
    if (pid == 0) {
        burst_child(fds[0], fds[1]);
    }
    expect(close(fds[1]) == 0, "burst parent close write");
    for (;;) {
        int n = read(fds[0], buf, sizeof(buf));
        expect(n >= 0, "burst read");
        if (n == 0) {
            break;
        }
        for (int i = 0; i < n; i = i + 1) {
            expect(buf[i] == pattern(9, total + i), "burst data");
        }
        total = total + n;
    }
    expect(total == BURST_BYTES, "burst total");
    expect(close(fds[0]) == 0, "burst close read");
    expect(wait(&status) == pid, "burst wait");
    expect(status == 91, "burst status");
}

static void reopen_cycles(void) {
    int status = 0;

    printf("pipestress: reopen cycles %d\n", REOPEN_ROUNDS);
    for (int r = 0; r < REOPEN_ROUNDS; r = r + 1) {
        int fds[2];
        int pid;
        char in[17];
        char out[17];

        expect(pipe(fds) == 0, "reopen pipe");
        pid = fork();
        expect(pid >= 0, "reopen fork");
        if (pid == 0) {
            expect(close(fds[1]) == 0, "reopen child close write");
            if (read(fds[0], in, sizeof(in)) != (int)sizeof(in)) {
                exit(51);
            }
            for (int i = 0; i < (int)sizeof(in); i = i + 1) {
                if (in[i] != pattern(r, i)) {
                    exit(52);
                }
            }
            expect(close(fds[0]) == 0, "reopen child close read");
            exit(100 + (r & 7));
        }
        expect(close(fds[0]) == 0, "reopen parent close read");
        for (int i = 0; i < (int)sizeof(out); i = i + 1) {
            out[i] = pattern(r, i);
        }
        expect(write(fds[1], out, sizeof(out)) == (int)sizeof(out), "reopen write");
        expect(close(fds[1]) == 0, "reopen parent close write");
        expect(wait(&status) == pid, "reopen wait");
        expect(status == 100 + (r & 7), "reopen status");
    }
}

int main(void) {
    printf("pipestress: start\n");
    stream_fanout();
    pingpong();
    burst_transfer();
    reopen_cycles();
    pass("pipestress");
    return 0;
}

#include "user.h"

#define WRITERS 6
#define READERS 5
#define BYTES_PER_WRITER 70000
#define WRITE_CHUNK 73
#define READ_CHUNK 89

struct result {
    int role;
    int id;
    int status;
    int total;
    int cpu_mask;
    int counts[WRITERS];
};

static void expect(int cond, const char* msg) {
    if (!cond) {
        fail("pipemc", msg);
    }
}

static int cpubit(int cpu) {
    if (cpu < 0 || cpu >= 8) {
        return 0;
    }
    return 1 << cpu;
}

static void sample_cpu(int* mask) {
    struct procinfo info;

    if (getprocinfo(&info) == 0) {
        *mask = *mask | cpubit(info.cpu_id);
    }
}

static char writer_byte(int writer) {
    return (char)('A' + writer);
}

static void send_result(int fd, struct result* r) {
    if (write(fd, r, sizeof(*r)) != (int)sizeof(*r)) {
        exit(120);
    }
}

static void writer_proc(int id, int data_r, int data_w, int result_r, int result_w) {
    struct result r;
    char buf[WRITE_CHUNK];
    int sent = 0;

    memset(&r, 0, sizeof(r));
    r.role = 1;
    r.id = id;
    r.status = 1;

    expect(close(data_r) == 0, "writer close data read");
    expect(close(result_r) == 0, "writer close result read");
    for (int i = 0; i < WRITE_CHUNK; i = i + 1) {
        buf[i] = writer_byte(id);
    }

    while (sent < BYTES_PER_WRITER) {
        int n = BYTES_PER_WRITER - sent;
        if (n > WRITE_CHUNK) {
            n = WRITE_CHUNK;
        }
        if (write(data_w, buf, n) != n) {
            r.status = 20;
            break;
        }
        sent = sent + n;
        r.total = sent;
        if ((sent & 2047) == 0) {
            sample_cpu(&r.cpu_mask);
        }
    }
    sample_cpu(&r.cpu_mask);
    expect(close(data_w) == 0, "writer close data write");
    send_result(result_w, &r);
    expect(close(result_w) == 0, "writer close result write");
    exit(r.status == 1 ? 70 + id : r.status);
}

static void reader_proc(int id, int data_r, int data_w, int result_r, int result_w) {
    struct result r;
    char buf[READ_CHUNK];

    memset(&r, 0, sizeof(r));
    r.role = 2;
    r.id = id;
    r.status = 1;

    expect(close(data_w) == 0, "reader close data write");
    expect(close(result_r) == 0, "reader close result read");
    for (;;) {
        int n = read(data_r, buf, sizeof(buf));
        if (n < 0) {
            r.status = 30;
            break;
        }
        if (n == 0) {
            break;
        }
        for (int i = 0; i < n; i = i + 1) {
            int writer = buf[i] - 'A';
            if (writer < 0 || writer >= WRITERS) {
                r.status = 31;
            } else {
                r.counts[writer] = r.counts[writer] + 1;
                r.total = r.total + 1;
            }
        }
        sample_cpu(&r.cpu_mask);
        if (r.status != 1) {
            break;
        }
    }
    sample_cpu(&r.cpu_mask);
    expect(close(data_r) == 0, "reader close data read");
    send_result(result_w, &r);
    expect(close(result_w) == 0, "reader close result write");
    exit(r.status == 1 ? 90 + id : r.status);
}

int main(void) {
    int data[2];
    int result_pipe[2];
    int pids[WRITERS + READERS];
    int seen[WRITERS + READERS];
    int writer_totals[WRITERS];
    int reader_totals[WRITERS];
    int reader_sum = 0;
    int cpu_mask = 0;
    int status = 0;

    printf("pipemc: writers %d readers %d bytes_per_writer %d\n",
           WRITERS, READERS, BYTES_PER_WRITER);
    expect(pipe(data) == 0, "data pipe");
    expect(pipe(result_pipe) == 0, "result pipe");

    for (int i = 0; i < WRITERS + READERS; i = i + 1) {
        seen[i] = 0;
    }
    for (int i = 0; i < WRITERS; i = i + 1) {
        writer_totals[i] = 0;
        reader_totals[i] = 0;
    }

    for (int i = 0; i < READERS; i = i + 1) {
        int idx = i;
        pids[idx] = fork();
        expect(pids[idx] >= 0, "reader fork");
        if (pids[idx] == 0) {
            reader_proc(i, data[0], data[1], result_pipe[0], result_pipe[1]);
        }
    }
    for (int i = 0; i < WRITERS; i = i + 1) {
        int idx = READERS + i;
        pids[idx] = fork();
        expect(pids[idx] >= 0, "writer fork");
        if (pids[idx] == 0) {
            writer_proc(i, data[0], data[1], result_pipe[0], result_pipe[1]);
        }
    }

    expect(close(data[0]) == 0, "parent close data read");
    expect(close(data[1]) == 0, "parent close data write");
    expect(close(result_pipe[1]) == 0, "parent close result write");

    for (int got = 0; got < WRITERS + READERS; got = got + 1) {
        struct result r;
        int n = read(result_pipe[0], &r, sizeof(r));

        expect(n == (int)sizeof(r), "result read");
        expect(r.status == 1, "child reported failure");
        cpu_mask = cpu_mask | r.cpu_mask;
        if (r.role == 1) {
            expect(r.id >= 0 && r.id < WRITERS, "writer id");
            expect(r.total == BYTES_PER_WRITER, "writer total");
            writer_totals[r.id] = writer_totals[r.id] + r.total;
        } else if (r.role == 2) {
            expect(r.id >= 0 && r.id < READERS, "reader id");
            reader_sum = reader_sum + r.total;
            for (int i = 0; i < WRITERS; i = i + 1) {
                reader_totals[i] = reader_totals[i] + r.counts[i];
            }
        } else {
            fail("pipemc", "bad role");
        }
    }
    expect(read(result_pipe[0], &status, sizeof(status)) == 0, "result eof");
    expect(close(result_pipe[0]) == 0, "parent close result read");

    for (int i = 0; i < WRITERS; i = i + 1) {
        expect(writer_totals[i] == BYTES_PER_WRITER, "writer aggregate");
        expect(reader_totals[i] == BYTES_PER_WRITER, "reader aggregate");
    }
    expect(reader_sum == WRITERS * BYTES_PER_WRITER, "reader sum");
    expect(cpu_mask != 0, "cpu mask");

    for (int done = 0; done < WRITERS + READERS; done = done + 1) {
        int pid = wait(&status);
        int matched = 0;

        expect(pid > 0, "wait child");
        for (int i = 0; i < WRITERS + READERS; i = i + 1) {
            if (pid == pids[i]) {
                expect(seen[i] == 0, "duplicate wait");
                seen[i] = 1;
                matched = 1;
                if (i < READERS) {
                    expect(status == 90 + i, "reader status");
                } else {
                    expect(status == 70 + (i - READERS), "writer status");
                }
            }
        }
        expect(matched, "unknown child");
    }
    expect(wait(0) == -1, "leftover child");
    printf("pipemc: total %d cpu_mask %x\n", reader_sum, cpu_mask);
    pass("pipemc");
    return 0;
}

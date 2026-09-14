/* lowprio-watch — kill the lowprio group when the machine starts to thrash.
 *
 * A cgroup ceiling (memory.max) kills only when reclaim makes no progress.
 * File-backed memory — mmap'd .olean files, page cache — can always be
 * reclaimed and read back from disk, so a build at its ceiling never dies:
 * it evicts and re-reads the same pages forever, and the whole VM stalls
 * behind the saturated disk. The kernel counts each such re-read as a
 * "refault" in /proc/vmstat. This program polls that counter and, when the
 * refault rate stays above a threshold for long enough, kills the lowprio
 * group. If the group is empty, or contributes only a small share of the
 * refaults, the thrash comes from somewhere else, and it kills the process
 * the kernel's own OOM killer would pick — the one with the highest
 * oom_score.
 *
 * It has to keep working while everything else is stuck, so it is linked
 * statically, locks itself into RAM, reads only procfs and cgroupfs, keeps
 * its footprint to a few pages, and asks the kernel OOM killer to spare it.
 *
 * Usage: lowprio-watch [options]
 *   --rate N       refaults per second that count as thrashing (25000)
 *   --hold S       seconds the rate must persist before acting (5)
 *   --interval S   polling interval in seconds (1)
 *   --root DIR     cgroup v2 mount point (/sys/fs/cgroup)
 *   --group NAME   the capped group under the root (lowprio)
 *   --proc DIR     procfs mount point (/proc)
 *   --log FILE     append events to FILE (default: stderr)
 *   --dry-run      log what would be killed, kill nothing
 *   --no-escalate  never kill outside the group
 *   --no-lock      do not mlockall / renice / adjust the OOM score (tests)
 *   --max-ticks N  exit after N polls (tests)
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <getopt.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <time.h>
#include <unistd.h>

static const char *cgroup_root = "/sys/fs/cgroup";
static const char *group_name = "lowprio";
static const char *proc_dir = "/proc";
static const char *log_path = NULL;
static double rate_limit = 25000; /* pages per second */
static double hold = 5;           /* seconds */
static double interval = 1;       /* seconds */
static int dry_run = 0;
static int escalate = 1;
static int lock_memory = 1;
static long max_ticks = -1;

static int log_fd = 2;
static char buf[1 << 16]; /* one shared read buffer; never allocate later */
static char path[4096];

/* ------------------------------------------------------------------------ */
/* small I/O helpers                                                        */
/* ------------------------------------------------------------------------ */
static double now(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
}

static void logmsg(const char *fmt, ...)
{
    char line[1024];
    time_t t = time(NULL);
    struct tm tm;
    gmtime_r(&t, &tm); /* UTC: localtime would read /etc/localtime */
    int n = strftime(line, sizeof line, "%Y-%m-%dT%H:%M:%SZ ", &tm);
    va_list ap;
    va_start(ap, fmt);
    n += vsnprintf(line + n, sizeof line - n, fmt, ap);
    va_end(ap);
    if (n > (int)sizeof line - 2)
        n = sizeof line - 2;
    line[n++] = '\n';
    if (write(log_fd, line, n) < 0)
        ; /* nowhere to complain */
}

/* Read a whole file into `buf`; return its length or -1. */
static int slurp(const char *file)
{
    int fd = open(file, O_RDONLY | O_CLOEXEC);
    if (fd < 0)
        return -1;
    size_t len = 0;
    for (;;) {
        ssize_t got = read(fd, buf + len, sizeof buf - 1 - len);
        if (got <= 0)
            break;
        len += got;
        if (len >= sizeof buf - 1)
            break;
    }
    close(fd);
    buf[len] = '\0';
    return len;
}

static int spill(const char *file, const char *value)
{
    int fd = open(file, O_WRONLY | O_CLOEXEC);
    if (fd < 0)
        return -1;
    int ok = write(fd, value, strlen(value)) == (ssize_t)strlen(value);
    close(fd);
    return ok ? 0 : -1;
}

/* The value of `key` in a "key value" per line file, or -1. */
static long long counter(const char *file, const char *key)
{
    if (slurp(file) < 0)
        return -1;
    size_t klen = strlen(key);
    for (char *line = buf; line && *line; ) {
        char *next = strchr(line, '\n');
        if (next)
            *next++ = '\0';
        if (strncmp(line, key, klen) == 0 && line[klen] == ' ')
            return strtoll(line + klen + 1, NULL, 10);
        line = next;
    }
    return -1;
}

/* ------------------------------------------------------------------------ */
/* the two signals and the two actions                                      */
/* ------------------------------------------------------------------------ */
static long long machine_refaults(void)
{
    snprintf(path, sizeof path, "%s/vmstat", proc_dir);
    long long n = counter(path, "workingset_refault_file");
    if (n < 0)
        n = counter(path, "workingset_refault"); /* kernels before 5.9 */
    return n;
}

static long long group_refaults(void)
{
    snprintf(path, sizeof path, "%s/%s/memory.stat", cgroup_root, group_name);
    return counter(path, "workingset_refault_file");
}

static int group_members(void)
{
    snprintf(path, sizeof path, "%s/%s/cgroup.procs", cgroup_root, group_name);
    if (slurp(path) < 0)
        return 0;
    int n = 0;
    for (char *p = buf; *p; p++)
        if (*p == '\n')
            n++;
    if (buf[0] && buf[strlen(buf) - 1] != '\n')
        n++;
    return n;
}

static int kill_group(void)
{
    snprintf(path, sizeof path, "%s/%s/cgroup.kill", cgroup_root, group_name);
    return spill(path, "1");
}

/* The process with the highest oom_score, excluding init and ourselves. */
static pid_t victim(long *score_out, char *comm, size_t comm_size)
{
    DIR *dir = opendir(proc_dir);
    if (!dir)
        return -1;
    pid_t self = getpid(), best = -1;
    long best_score = -1;
    struct dirent *ent;
    while ((ent = readdir(dir))) {
        char *end;
        long pid = strtol(ent->d_name, &end, 10);
        if (*end || pid <= 1 || pid == self)
            continue;
        snprintf(path, sizeof path, "%s/%s/oom_score", proc_dir, ent->d_name);
        if (slurp(path) <= 0)
            continue;
        long score = strtol(buf, NULL, 10);
        if (score > best_score) {
            best_score = score;
            best = pid;
        }
    }
    closedir(dir);
    if (best > 0) {
        snprintf(path, sizeof path, "%s/%ld/comm", proc_dir, (long)best);
        int n = slurp(path);
        if (n > 0 && buf[n - 1] == '\n')
            buf[n - 1] = '\0';
        snprintf(comm, comm_size, "%s", n > 0 ? buf : "?");
    }
    *score_out = best_score;
    return best;
}

/* The group is blamed when it produces at least this share of the refaults.
 * A build at its own ceiling accounts for nearly all of them; a few idle
 * members of the group squeezed by pressure from elsewhere account for
 * little, and killing them would not help. */
#define GROUP_SHARE 0.25

static void act(double rate, double group_rate)
{
    const char *verb = dry_run ? "would kill" : "killed";
    int members = group_members();
    if (members > 0 && group_rate >= GROUP_SHARE * rate) {
        if (!dry_run && kill_group() < 0)
            verb = "failed to kill";
        logmsg("%s the %s group (%d processes): %.0f refaults/s machine-wide, "
               "%.0f in the group", verb, group_name, members, rate, group_rate);
        return;
    }
    if (!escalate) {
        logmsg("thrashing at %.0f refaults/s, %.0f of them in the %s group "
               "(%d processes); escalation is off", rate, group_rate,
               group_name, members);
        return;
    }
    long score;
    char comm[64];
    pid_t pid = victim(&score, comm, sizeof comm);
    if (pid <= 0) {
        logmsg("thrashing at %.0f refaults/s but found nothing to kill", rate);
        return;
    }
    if (!dry_run && kill(pid, SIGKILL) < 0)
        verb = "failed to kill";
    logmsg("%s pid %ld (%s, oom_score %ld): %.0f refaults/s machine-wide, "
           "only %.0f in the %s group (%d processes)", verb, (long)pid, comm,
           score, rate, group_rate, group_name, members);
}

/* ------------------------------------------------------------------------ */
/* main loop                                                                */
/* ------------------------------------------------------------------------ */
static void pin_down(void)
{
    /* Stay resident and schedulable while everything else is stuck. */
    if (mlockall(MCL_CURRENT | MCL_FUTURE) < 0)
        logmsg("warning: mlockall failed: %s", strerror(errno));
    if (setpriority(PRIO_PROCESS, 0, -10) < 0)
        logmsg("warning: cannot raise priority: %s", strerror(errno));
    snprintf(path, sizeof path, "%s/self/oom_score_adj", proc_dir);
    if (spill(path, "-1000") < 0)
        logmsg("warning: cannot exempt myself from the OOM killer: %s",
               strerror(errno));
}

static void nap(double seconds)
{
    struct timespec ts = {(time_t)seconds, (long)((seconds - (time_t)seconds) * 1e9)};
    while (nanosleep(&ts, &ts) < 0 && errno == EINTR)
        ;
}

static void usage(int status)
{
    fprintf(status ? stderr : stdout,
            "usage: lowprio-watch [--rate N] [--hold S] [--interval S] [--root DIR]\n"
            "                     [--group NAME] [--proc DIR] [--log FILE] [--dry-run]\n"
            "                     [--no-escalate] [--no-lock] [--max-ticks N]\n");
    exit(status);
}

int main(int argc, char **argv)
{
    static const struct option options[] = {
        {"rate", required_argument, NULL, 'r'},
        {"hold", required_argument, NULL, 'h'},
        {"interval", required_argument, NULL, 'i'},
        {"root", required_argument, NULL, 'R'},
        {"group", required_argument, NULL, 'g'},
        {"proc", required_argument, NULL, 'p'},
        {"log", required_argument, NULL, 'l'},
        {"dry-run", no_argument, NULL, 'n'},
        {"no-escalate", no_argument, NULL, 'E'},
        {"no-lock", no_argument, NULL, 'L'},
        {"max-ticks", required_argument, NULL, 't'},
        {"help", no_argument, NULL, 'H'},
        {NULL, 0, NULL, 0},
    };
    int opt;
    while ((opt = getopt_long(argc, argv, "", options, NULL)) != -1) {
        switch (opt) {
        case 'r': rate_limit = atof(optarg); break;
        case 'h': hold = atof(optarg); break;
        case 'i': interval = atof(optarg); break;
        case 'R': cgroup_root = optarg; break;
        case 'g': group_name = optarg; break;
        case 'p': proc_dir = optarg; break;
        case 'l': log_path = optarg; break;
        case 'n': dry_run = 1; break;
        case 'E': escalate = 0; break;
        case 'L': lock_memory = 0; break;
        case 't': max_ticks = atol(optarg); break;
        case 'H': usage(0);
        default: usage(1);
        }
    }
    if (rate_limit <= 0 || hold < 0 || interval <= 0)
        usage(1);

    if (log_path) {
        log_fd = open(log_path, O_WRONLY | O_APPEND | O_CREAT | O_CLOEXEC, 0644);
        if (log_fd < 0) {
            perror(log_path);
            return 1;
        }
    }
    if (lock_memory)
        pin_down();

    long long prev = machine_refaults();
    long long group_prev = group_refaults();
    if (prev < 0) {
        logmsg("error: no workingset_refault_file counter in %s/vmstat", proc_dir);
        return 1;
    }
    logmsg("started (pid %ld): kill after %.0f refaults/s for %g s%s%s",
           (long)getpid(), rate_limit, hold, dry_run ? ", dry run" : "",
           escalate ? "" : ", no escalation");

    double last = now(), hot = 0, quiet_until = 0;
    for (long tick = 0; max_ticks < 0 || tick < max_ticks; tick++) {
        nap(interval);
        double t = now(), elapsed = t - last;
        long long cur = machine_refaults(), group_cur = group_refaults();
        if (cur < 0)
            continue; /* transient read failure; keep the old baseline */
        double rate = (cur - prev) / elapsed;
        double group_rate = group_cur >= 0 && group_prev >= 0
                                ? (group_cur - group_prev) / elapsed : 0;
        prev = cur;
        group_prev = group_cur;
        last = t;
        if (t < quiet_until)
            continue; /* give the last kill time to take effect */
        hot = rate >= rate_limit ? hot + elapsed : 0;
        if (hot >= hold) {
            act(rate, group_rate);
            hot = 0;
            quiet_until = now() + hold;
        }
    }
    return 0;
}

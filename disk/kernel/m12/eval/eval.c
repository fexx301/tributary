/* M12 Tiny Static PID-1 Expression Evaluator (< 20 KiB with musl-gcc -Os -s -static).
 *
 * Lives directly inside a v1 tributary_stable slot (/srv/app/eval, strictly <= 61,440 B).
 * Uses zero stdio/printf/sscanf/malloc to keep static ELF size tiny (~15 KiB) without
 * touching the v1 61,440 B payload cap.
 *
 * Receives ZERO expected outputs, case names, or scripts from argv.
 * Evaluates /srv/app/manifest.txt -> /srv/app/<module>.expr against /etc/tributary/factor.conf
 * (or referenced config_ref), proves native root filesystem magic (0x54524942), device identity,
 * executable identity (/proc/self/exe), RO enforcement, and MAP_SHARED refusal, emits a structured
 * JSON boot record on fd 1 (/dev/console), and powers off cleanly when running as PID 1.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/mount.h>
#include <sys/reboot.h>
#include <sys/stat.h>
#include <sys/statfs.h>
#include <sys/sysmacros.h>
#include <sys/utsname.h>
#include <unistd.h>

#define TRIB_FS_MAGIC_EXPECTED 0x54524942UL

/* ---- Tiny zero-stdio output buffer ---- */
typedef struct {
    char *data;
    size_t len;
    size_t cap;
} sbuf_t;

static void b_putc(sbuf_t *b, char c) {
    if (b->len + 1 < b->cap) { b->data[b->len++] = c; b->data[b->len] = '\0'; }
}
static void b_puts(sbuf_t *b, const char *s) {
    if (!s) return;
    while (*s) b_putc(b, *s++);
}
static void b_ull(sbuf_t *b, unsigned long long v) {
    char tmp[32];
    int n = 0;
    if (v == 0) { b_putc(b, '0'); return; }
    while (v > 0) { tmp[n++] = (char)('0' + (v % 10ULL)); v /= 10ULL; }
    while (n > 0) b_putc(b, tmp[--n]);
}
static void b_ll(sbuf_t *b, long long v) {
    if (v < 0) { b_putc(b, '-'); b_ull(b, (unsigned long long)(-(v + 1)) + 1ULL); }
    else b_ull(b, (unsigned long long)v);
}
static void b_hex8(sbuf_t *b, unsigned long v) {
    static const char hx[] = "0123456789abcdef";
    b_puts(b, "0x");
    for (int i = 7; i >= 0; i--) b_putc(b, hx[(v >> (i * 4)) & 0xf]);
}
static void b_jstr(sbuf_t *b, const char *s) {
    static const char hx[] = "0123456789abcdef";
    b_putc(b, '"');
    for (const unsigned char *p = (const unsigned char *)s; p && *p; p++) {
        if (*p == '"') b_puts(b, "\\\"");
        else if (*p == '\\') b_puts(b, "\\\\");
        else if (*p == '\n') b_puts(b, "\\n");
        else if (*p == '\r') b_puts(b, "\\r");
        else if (*p == '\t') b_puts(b, "\\t");
        else if (*p < 0x20) {
            b_puts(b, "\\u00");
            b_putc(b, hx[(*p >> 4) & 0xf]);
            b_putc(b, hx[*p & 0xf]);
        } else b_putc(b, (char)*p);
    }
    b_putc(b, '"');
}

static void write_all(int fd, const char *buf, size_t len) {
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, buf + off, len - off);
        if (n <= 0) break;
        off += (size_t)n;
    }
}

static void path_join2(char *dst, size_t cap, const char *a, const char *b) {
    sbuf_t sb = { dst, 0, cap };
    dst[0] = '\0';
    b_puts(&sb, a);
    b_puts(&sb, b);
}
static void path_join3(char *dst, size_t cap, const char *a, const char *b, const char *c) {
    sbuf_t sb = { dst, 0, cap };
    dst[0] = '\0';
    b_puts(&sb, a);
    b_puts(&sb, b);
    b_puts(&sb, c);
}
static void path_join4(char *dst, size_t cap, const char *a, const char *b, const char *c, const char *d) {
    sbuf_t sb = { dst, 0, cap };
    dst[0] = '\0';
    b_puts(&sb, a);
    b_puts(&sb, b);
    b_puts(&sb, c);
    b_puts(&sb, d);
}
static void fmt_mm(char out[32], unsigned maj, unsigned min) {
    sbuf_t sb = { out, 0, 32 };
    out[0] = '\0';
    b_ull(&sb, maj);
    b_putc(&sb, ':');
    b_ull(&sb, min);
}
static void fmt_dev(const char *path, char out[32]) {
    struct stat st;
    if (lstat(path, &st) != 0) { strcpy(out, "-1:-1"); return; }
    fmt_mm(out, major(st.st_dev), minor(st.st_dev));
}

/* ---- Compact FIPS 180-4 SHA-256 ---- */
typedef struct {
    uint32_t state[8];
    uint64_t bitlen;
    uint8_t data[64];
    size_t datalen;
} sha256_ctx;

static const uint32_t K256[64] = {
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,
    0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,
    0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,
    0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,
    0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,
    0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2
};

static inline uint32_t rotr32(uint32_t x, unsigned n) { return (x >> n) | (x << (32 - n)); }

static void sha256_transform(sha256_ctx *ctx, const uint8_t blk[64]) {
    uint32_t m[64];
    for (int i = 0; i < 16; i++)
        m[i] = ((uint32_t)blk[i*4]<<24)|((uint32_t)blk[i*4+1]<<16)|((uint32_t)blk[i*4+2]<<8)|blk[i*4+3];
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = rotr32(m[i-15],7) ^ rotr32(m[i-15],18) ^ (m[i-15] >> 3);
        uint32_t s1 = rotr32(m[i-2],17) ^ rotr32(m[i-2],19) ^ (m[i-2] >> 10);
        m[i] = m[i-16] + s0 + m[i-7] + s1;
    }
    uint32_t a=ctx->state[0], b=ctx->state[1], c=ctx->state[2], d=ctx->state[3];
    uint32_t e=ctx->state[4], f=ctx->state[5], g=ctx->state[6], h=ctx->state[7];
    for (int i = 0; i < 64; i++) {
        uint32_t S1 = rotr32(e,6) ^ rotr32(e,11) ^ rotr32(e,25);
        uint32_t ch = (e & f) ^ ((~e) & g);
        uint32_t t1 = h + S1 + ch + K256[i] + m[i];
        uint32_t S0 = rotr32(a,2) ^ rotr32(a,13) ^ rotr32(a,22);
        uint32_t maj = (a & b) ^ (a & c) ^ (b & c);
        uint32_t t2 = S0 + maj;
        h = g; g = f; f = e; e = d + t1;
        d = c; c = b; b = a; a = t1 + t2;
    }
    ctx->state[0]+=a; ctx->state[1]+=b; ctx->state[2]+=c; ctx->state[3]+=d;
    ctx->state[4]+=e; ctx->state[5]+=f; ctx->state[6]+=g; ctx->state[7]+=h;
}

static void sha256_init(sha256_ctx *ctx) {
    ctx->datalen = 0; ctx->bitlen = 0;
    ctx->state[0]=0x6a09e667; ctx->state[1]=0xbb67ae85; ctx->state[2]=0x3c6ef372; ctx->state[3]=0xa54ff53a;
    ctx->state[4]=0x510e527f; ctx->state[5]=0x9b05688c; ctx->state[6]=0x1f83d9ab; ctx->state[7]=0x5be0cd19;
}

static void sha256_update(sha256_ctx *ctx, const uint8_t *data, size_t len) {
    for (size_t i = 0; i < len; i++) {
        ctx->data[ctx->datalen++] = data[i];
        if (ctx->datalen == 64) {
            sha256_transform(ctx, ctx->data);
            ctx->bitlen += 512;
            ctx->datalen = 0;
        }
    }
}

static void sha256_final_hex(sha256_ctx *ctx, char out_hex[65]) {
    uint64_t total_bits = ctx->bitlen + ctx->datalen * 8;
    ctx->data[ctx->datalen++] = 0x80;
    if (ctx->datalen > 56) {
        while (ctx->datalen < 64) ctx->data[ctx->datalen++] = 0;
        sha256_transform(ctx, ctx->data);
        ctx->datalen = 0;
    }
    while (ctx->datalen < 56) ctx->data[ctx->datalen++] = 0;
    for (int i = 7; i >= 0; i--) ctx->data[56 + (7 - i)] = (uint8_t)(total_bits >> (i * 8));
    sha256_transform(ctx, ctx->data);
    static const char hex[] = "0123456789abcdef";
    for (int i = 0; i < 8; i++)
        for (int j = 7; j >= 0; j--)
            out_hex[i*8 + (7 - j)] = hex[(ctx->state[i] >> (j * 4)) & 0xf];
    out_hex[64] = '\0';
}

static int sha256_file(const char *path, char out_hex[65]) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) { out_hex[0] = '\0'; return -1; }
    sha256_ctx ctx;
    sha256_init(&ctx);
    uint8_t buf[4096];
    ssize_t n;
    while ((n = read(fd, buf, sizeof(buf))) > 0)
        sha256_update(&ctx, buf, (size_t)n);
    close(fd);
    if (n < 0) { out_hex[0] = '\0'; return -1; }
    sha256_final_hex(&ctx, out_hex);
    return 0;
}

static ssize_t read_all_text(const char *path, char *buf, size_t cap) {
    int fd = open(path, O_RDONLY);
    if (fd < 0) { buf[0] = '\0'; return -1; }
    size_t tot = 0;
    while (tot + 1 < cap) {
        ssize_t n = read(fd, buf + tot, cap - 1 - tot);
        if (n <= 0) break;
        tot += (size_t)n;
    }
    close(fd);
    buf[tot] = '\0';
    return (ssize_t)tot;
}

static int is_ws(unsigned char c) { return c == ' ' || c == '\t' || c == '\r' || c == '\n'; }
static int is_dig(unsigned char c) { return c >= '0' && c <= '9'; }
static int is_aln(unsigned char c) {
    return (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || is_dig(c);
}

static void trim_inplace(char *s) {
    size_t n = strlen(s);
    while (n > 0 && is_ws((unsigned char)s[n - 1])) s[--n] = '\0';
    char *p = s;
    while (*p && is_ws((unsigned char)*p)) p++;
    if (p != s) memmove(s, p, strlen(p) + 1);
}

static void copy_trunc(char *dst, size_t cap, const char *src) {
    size_t i = 0;
    while (src && src[i] && i + 1 < cap) { dst[i] = src[i]; i++; }
    dst[i] = '\0';
}

/* ---- Minimal KV config parser ---- */
typedef struct {
    char key[64];
    char val[128];
} kv_pair;

static int parse_kv_text(const char *text, kv_pair *pairs, int max_pairs) {
    int cnt = 0;
    const char *p = text;
    while (*p && cnt < max_pairs) {
        const char *eol = strchr(p, '\n');
        size_t len = eol ? (size_t)(eol - p) : strlen(p);
        char line[256];
        if (len >= sizeof(line)) len = sizeof(line) - 1;
        memcpy(line, p, len);
        line[len] = '\0';
        trim_inplace(line);
        if (line[0] != '\0' && line[0] != '#') {
            char *eq = strchr(line, '=');
            if (eq) {
                *eq = '\0';
                char *k = line, *v = eq + 1;
                trim_inplace(k);
                trim_inplace(v);
                copy_trunc(pairs[cnt].key, sizeof(pairs[cnt].key), k);
                copy_trunc(pairs[cnt].val, sizeof(pairs[cnt].val), v);
                cnt++;
            }
        }
        p = eol ? eol + 1 : p + len;
    }
    return cnt;
}

static const char *kv_get(const kv_pair *pairs, int cnt, const char *key) {
    for (int i = 0; i < cnt; i++)
        if (strcmp(pairs[i].key, key) == 0) return pairs[i].val;
    return NULL;
}

static int valid_ident(const char *s, int allow_dot) {
    if (!s || !*s) return 0;
    for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
        if (is_aln(*p) || *p == '_' || *p == '-' || (allow_dot && *p == '.')) continue;
        return 0;
    }
    return 1;
}

static int parse_ll(const char *s, long long *out) {
    if (!s || !*s) return -1;
    int neg = 0;
    if (*s == '-') { neg = 1; s++; }
    else if (*s == '+') s++;
    if (!is_dig((unsigned char)*s)) return -1;
    unsigned long long v = 0;
    while (is_dig((unsigned char)*s)) { v = v * 10ULL + (unsigned long long)(*s - '0'); s++; }
    if (*s != '\0') return -1;
    *out = neg ? -(long long)v : (long long)v;
    return 0;
}

/* ---- Recursive-descent integer arithmetic & assertion evaluator ---- */
typedef struct {
    const char *p;
    long long x;
    long long f;
    int err;
    char errmsg[160];
} parser_t;

static void skip_hws(parser_t *ps) {
    while (*ps->p == ' ' || *ps->p == '\t' || *ps->p == '\r') ps->p++;
}

static long long parse_expr(parser_t *ps);

static long long parse_factor(parser_t *ps) {
    skip_hws(ps);
    if (ps->err) return 0;
    if (*ps->p == '-') { ps->p++; return -parse_factor(ps); }
    if (*ps->p == '+') { ps->p++; return parse_factor(ps); }
    if (*ps->p == '(') {
        ps->p++;
        long long v = parse_expr(ps);
        skip_hws(ps);
        if (*ps->p != ')') { ps->err = 1; strcpy(ps->errmsg, "expected ')'"); return 0; }
        ps->p++;
        return v;
    }
    if (is_dig((unsigned char)*ps->p)) {
        long long v = 0;
        while (is_dig((unsigned char)*ps->p)) { v = v * 10 + (*ps->p - '0'); ps->p++; }
        return v;
    }
    if (*ps->p == 'x' && !is_aln((unsigned char)ps->p[1]) && ps->p[1] != '_') { ps->p++; return ps->x; }
    if (*ps->p == 'f' && !is_aln((unsigned char)ps->p[1]) && ps->p[1] != '_') { ps->p++; return ps->f; }
    ps->err = 1;
    strcpy(ps->errmsg, "unexpected token");
    return 0;
}

static long long parse_term(parser_t *ps) {
    long long v = parse_factor(ps);
    while (!ps->err) {
        skip_hws(ps);
        if (*ps->p == '*') { ps->p++; v *= parse_factor(ps); }
        else if (*ps->p == '/') {
            ps->p++;
            long long r = parse_factor(ps);
            if (r == 0) { ps->err = 1; strcpy(ps->errmsg, "division by zero"); return 0; }
            v /= r;
        } else break;
    }
    return v;
}

static long long parse_expr(parser_t *ps) {
    long long v = parse_term(ps);
    while (!ps->err) {
        skip_hws(ps);
        if (*ps->p == '+') { ps->p++; v += parse_term(ps); }
        else if (*ps->p == '-') { ps->p++; v -= parse_term(ps); }
        else break;
    }
    return v;
}

static int eval_program(const char *src, long long x, long long f, long long *out_val, char errmsg[160]) {
    parser_t ps;
    memset(&ps, 0, sizeof(ps));
    ps.p = src;
    ps.x = x;
    ps.f = f;
    int have_val = 0;
    long long val = 0;

    while (!ps.err) {
        while (*ps.p && (is_ws((unsigned char)*ps.p) || *ps.p == ';')) ps.p++;
        if (!*ps.p) break;
        if (*ps.p == '#') {
            while (*ps.p && *ps.p != '\n') ps.p++;
            continue;
        }
        if (strncmp(ps.p, "assert", 6) == 0 && !is_aln((unsigned char)ps.p[6]) && ps.p[6] != '_') {
            ps.p += 6;
            skip_hws(&ps);
            if (*ps.p != '(') { ps.err = 1; strcpy(ps.errmsg, "expected '(' after assert"); break; }
            ps.p++;
            long long lhs = parse_expr(&ps);
            if (ps.err) break;
            skip_hws(&ps);
            int op = 0;
            if (ps.p[0] == '>' && ps.p[1] == '=') { op = 2; ps.p += 2; }
            else if (ps.p[0] == '<' && ps.p[1] == '=') { op = 4; ps.p += 2; }
            else if (ps.p[0] == '=' && ps.p[1] == '=') { op = 5; ps.p += 2; }
            else if (ps.p[0] == '!' && ps.p[1] == '=') { op = 6; ps.p += 2; }
            else if (ps.p[0] == '>') { op = 1; ps.p += 1; }
            else if (ps.p[0] == '<') { op = 3; ps.p += 1; }
            else { ps.err = 1; strcpy(ps.errmsg, "expected comparison in assert"); break; }
            long long rhs = parse_expr(&ps);
            if (ps.err) break;
            skip_hws(&ps);
            char msg[128] = "assertion failed";
            if (*ps.p == ',') {
                ps.p++;
                skip_hws(&ps);
                size_t mi = 0;
                while (*ps.p && *ps.p != ')' && mi + 1 < sizeof(msg)) msg[mi++] = *ps.p++;
                msg[mi] = '\0';
                trim_inplace(msg);
            }
            if (*ps.p != ')') { ps.err = 1; strcpy(ps.errmsg, "expected ')' after assert"); break; }
            ps.p++;
            int ok = 0;
            if (op == 1) ok = (lhs > rhs);
            else if (op == 2) ok = (lhs >= rhs);
            else if (op == 3) ok = (lhs < rhs);
            else if (op == 4) ok = (lhs <= rhs);
            else if (op == 5) ok = (lhs == rhs);
            else if (op == 6) ok = (lhs != rhs);
            if (!ok) { ps.err = 1; copy_trunc(ps.errmsg, sizeof(ps.errmsg), msg); break; }
            continue;
        }
        val = parse_expr(&ps);
        if (ps.err) break;
        have_val = 1;
    }

    if (ps.err) { copy_trunc(errmsg, 160, ps.errmsg); return -1; }
    if (!have_val) { strcpy(errmsg, "empty expression"); return -1; }
    *out_val = val;
    errmsg[0] = '\0';
    return 0;
}

/* ---- Sorted payload directory collection ---- */
typedef struct {
    char rel[320];
    char full[640];
} file_ent;

static void collect_dir(const char *root_prefix, const char *rel_dir, file_ent *list, int *cnt, int cap) {
    char dpath[320];
    path_join3(dpath, sizeof(dpath), root_prefix, "/", rel_dir);
    DIR *d = opendir(dpath);
    if (!d) return;
    struct dirent *de;
    while ((de = readdir(d)) != NULL && *cnt < cap) {
        if (strcmp(de->d_name, ".") == 0 || strcmp(de->d_name, "..") == 0) continue;
        char full[640], rel[320];
        path_join3(full, sizeof(full), dpath, "/", de->d_name);
        path_join3(rel, sizeof(rel), rel_dir, "/", de->d_name);
        struct stat st;
        if (lstat(full, &st) == 0 && S_ISREG(st.st_mode)) {
            copy_trunc(list[*cnt].rel, sizeof(list[*cnt].rel), rel);
            copy_trunc(list[*cnt].full, sizeof(list[*cnt].full), full);
            (*cnt)++;
        }
    }
    closedir(d);
}

static void sort_files(file_ent *list, int cnt) {
    for (int i = 1; i < cnt; i++) {
        file_ent key = list[i];
        int j = i - 1;
        while (j >= 0 && strcmp(list[j].rel, key.rel) > 0) {
            list[j + 1] = list[j];
            j--;
        }
        list[j + 1] = key;
    }
}

/* Extract the 5th space-separated field (mountpoint) from one /proc/self/mountinfo line */
static int mountinfo_line_matches(const char *ln, size_t len, const char *target_mp) {
    size_t i = 0;
    for (int f = 0; f < 4; f++) {
        while (i < len && ln[i] != ' ') i++;
        while (i < len && ln[i] == ' ') i++;
    }
    size_t start = i;
    while (i < len && ln[i] != ' ') i++;
    size_t flen = i - start;
    return flen == strlen(target_mp) && memcmp(ln + start, target_mp, flen) == 0;
}

/* Static buffers in BSS (zero stack bloat, zero heap/malloc linked!) */
static char g_mountinfo[8192];
static char g_rec_buf[65536];
static file_ent g_files[64];

int main(int argc, char **argv) {
    const char *root_prefix = "";
    int is_pid1 = (getpid() == 1);
    if (argc > 2 || (argc == 2 && is_pid1)) {
        const char msg[] = "extra startup arguments forbidden\n";
        write_all(2, msg, sizeof(msg) - 1);
        return 2;
    }
    if (argc == 2) root_prefix = argv[1];

    if (is_pid1) {
        mount("proc", "/proc", "proc", 0, NULL);
        mount("sysfs", "/sys", "sysfs", 0, NULL);
        if (access("/dev/console", F_OK) != 0)
            mount("devtmpfs", "/dev", "devtmpfs", 0, NULL);
    }

    char root_path[256];
    path_join2(root_path, sizeof(root_path), root_prefix, "/");
    struct statfs sfs;
    memset(&sfs, 0, sizeof(sfs));
    statfs(root_path, &sfs);

    char exe_real[256] = "";
    ssize_t elen = readlink("/proc/self/exe", exe_real, sizeof(exe_real) - 1);
    if (elen > 0) exe_real[elen] = '\0';

    char exe_sha[65] = "";
    struct stat exe_st;
    memset(&exe_st, 0, sizeof(exe_st));
    stat("/proc/self/exe", &exe_st);
    sha256_file("/proc/self/exe", exe_sha);

    char dev_root[32], dev_srv[32], dev_etc[32], dev_exe[32];
    char p_srv[280], p_etc[280], p_man[280], p_cfg[280], p_obs[280], ro_probe[300];
    path_join2(p_srv, sizeof(p_srv), root_prefix, "/srv/app");
    path_join2(p_etc, sizeof(p_etc), root_prefix, "/etc/tributary");
    path_join2(p_man, sizeof(p_man), root_prefix, "/srv/app/manifest.txt");
    path_join2(p_cfg, sizeof(p_cfg), root_prefix, "/etc/tributary/factor.conf");
    path_join2(p_obs, sizeof(p_obs), root_prefix, "/srv/app/obsolete.txt");
    path_join2(ro_probe, sizeof(ro_probe), root_prefix, "/srv/app/.m12_ro_probe");

    fmt_dev(root_path, dev_root);
    fmt_dev(p_srv, dev_srv);
    fmt_dev(p_etc, dev_etc);
    fmt_mm(dev_exe, major(exe_st.st_dev), minor(exe_st.st_dev));

    int ro_fd = open(ro_probe, O_CREAT | O_WRONLY, 0600);
    int ro_enforced = 0;
    if (ro_fd < 0 && errno == EROFS) ro_enforced = 1;
    else if (ro_fd >= 0) close(ro_fd);

    int shared_mmap_refused = 0, shared_mmap_errno = 0;
    int mfd = open(p_man, O_RDONLY);
    if (mfd >= 0) {
        void *p = mmap(NULL, 4096, PROT_READ, MAP_SHARED, mfd, 0);
        if (p == MAP_FAILED) {
            shared_mmap_errno = errno;
            if (errno == EOPNOTSUPP) shared_mmap_refused = 1;
        } else munmap(p, 4096);
        close(mfd);
    }

    /* Evaluate manifest -> expression + configuration from native root */
    int app_ok = 0;
    long long app_result = 0, input_val = 0, factor_val = 0;
    char mod_name[96] = "", cfg_file[96] = "factor.conf", label_val[96] = "";
    char expr_path[400] = "", active_cfg_path[400] = "";
    char dev_expr[32] = "-1:-1", dev_cfg[32] = "-1:-1";
    char app_err[160] = "";
    int obsolete_absent = (access(p_obs, F_OK) != 0);

    char man_txt[1024], cfg_txt[1024], expr_txt[2048];
    if (read_all_text(p_man, man_txt, sizeof(man_txt)) < 0) {
        strcpy(app_err, "missing /srv/app/manifest.txt");
    } else {
        kv_pair mkv[16];
        int mcnt = parse_kv_text(man_txt, mkv, 16);
        const char *mn = kv_get(mkv, mcnt, "module");
        if (!mn || !valid_ident(mn, 0)) {
            strcpy(app_err, "invalid module in manifest.txt");
        } else {
            copy_trunc(mod_name, sizeof(mod_name), mn);
            path_join4(expr_path, sizeof(expr_path), root_prefix, "/srv/app/", mod_name, ".expr");
            fmt_dev(expr_path, dev_expr);
            if (read_all_text(expr_path, expr_txt, sizeof(expr_txt)) < 0) {
                strcpy(app_err, "missing expression file");
            } else if (read_all_text(p_cfg, cfg_txt, sizeof(cfg_txt)) < 0) {
                strcpy(app_err, "missing /etc/tributary/factor.conf");
            } else {
                kv_pair ckv[16];
                int ccnt = parse_kv_text(cfg_txt, ckv, 16);
                copy_trunc(active_cfg_path, sizeof(active_cfg_path), p_cfg);
                const char *cref = kv_get(ckv, ccnt, "config_ref");
                int cfg_ok = 1;
                if (cref) {
                    if (!valid_ident(cref, 1)) {
                        strcpy(app_err, "invalid config_ref");
                        cfg_ok = 0;
                    } else {
                        copy_trunc(cfg_file, sizeof(cfg_file), cref);
                        path_join3(active_cfg_path, sizeof(active_cfg_path), root_prefix, "/etc/tributary/", cref);
                        if (read_all_text(active_cfg_path, cfg_txt, sizeof(cfg_txt)) < 0) {
                            strcpy(app_err, "missing referenced config");
                            cfg_ok = 0;
                        } else ccnt = parse_kv_text(cfg_txt, ckv, 16);
                    }
                }
                if (cfg_ok) {
                    fmt_dev(active_cfg_path, dev_cfg);
                    const char *in_s = kv_get(ckv, ccnt, "input");
                    const char *fa_s = kv_get(ckv, ccnt, "factor");
                    const char *lb_s = kv_get(ckv, ccnt, "label");
                    if (lb_s) copy_trunc(label_val, sizeof(label_val), lb_s);
                    if (parse_ll(in_s, &input_val) != 0 || parse_ll(fa_s, &factor_val) != 0) {
                        strcpy(app_err, "missing input or factor in config");
                    } else if (eval_program(expr_txt, input_val, factor_val, &app_result, app_err) == 0) {
                        app_ok = 1;
                    }
                }
            }
        }
    }

    struct utsname u;
    memset(&u, 0, sizeof(u));
    uname(&u);

    char boot_id[128] = "", cmdline[1024] = "", pid1_comm[64] = "", root_mi_line[512] = "";
    read_all_text("/proc/sys/kernel/random/boot_id", boot_id, sizeof(boot_id)); trim_inplace(boot_id);
    read_all_text("/proc/cmdline", cmdline, sizeof(cmdline)); trim_inplace(cmdline);
    read_all_text("/proc/1/comm", pid1_comm, sizeof(pid1_comm)); trim_inplace(pid1_comm);
    read_all_text("/proc/self/mountinfo", g_mountinfo, sizeof(g_mountinfo));

    const char *target_mp = root_prefix[0] ? root_prefix : "/";
    for (const char *p = g_mountinfo; *p; ) {
        const char *eol = strchr(p, '\n');
        size_t len = eol ? (size_t)(eol - p) : strlen(p);
        if (mountinfo_line_matches(p, len, target_mp)) {
            size_t cl = len < sizeof(root_mi_line) - 1 ? len : sizeof(root_mi_line) - 1;
            memcpy(root_mi_line, p, cl);
            root_mi_line[cl] = '\0';
        }
        p = eol ? eol + 1 : p + len;
    }

    int fcnt = 0;
    collect_dir(root_prefix, "srv/app", g_files, &fcnt, 64);
    collect_dir(root_prefix, "etc/tributary", g_files, &fcnt, 64);
    sort_files(g_files, fcnt);

    int exit_status = app_ok ? 0 : 3;
    sbuf_t ob = { g_rec_buf, 0, sizeof(g_rec_buf) };
    g_rec_buf[0] = '\0';

    b_puts(&ob, "M12_BOOT_RECORD_BEGIN\n{\n");
    b_puts(&ob, "  \"schema\": \"m12-native-root-record-v1\",\n");
    b_puts(&ob, "  \"pid\": "); b_ll(&ob, (long long)getpid()); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"ppid\": "); b_ll(&ob, (long long)getppid()); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"pid1_comm\": "); b_jstr(&ob, pid1_comm); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"proc_cmdline\": "); b_jstr(&ob, cmdline); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"kernel_release\": "); b_jstr(&ob, u.release); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"machine_arch\": "); b_jstr(&ob, u.machine); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"boot_id\": "); b_jstr(&ob, boot_id); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"root_fs_magic\": \""); b_hex8(&ob, (unsigned long)sfs.f_type); b_puts(&ob, "\",\n");
    b_puts(&ob, "  \"root_fs_magic_is_trib\": "); b_puts(&ob, ((unsigned long)sfs.f_type == TRIB_FS_MAGIC_EXPECTED) ? "true" : "false"); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"root_mountinfo_line\": "); b_jstr(&ob, root_mi_line); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"full_mountinfo\": "); b_jstr(&ob, g_mountinfo); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"exe_realpath\": "); b_jstr(&ob, exe_real); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"exe_sha256\": "); b_jstr(&ob, exe_sha); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"exe_size\": "); b_ll(&ob, (long long)exe_st.st_size); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"exe_dev\": "); b_jstr(&ob, dev_exe); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"root_dev\": "); b_jstr(&ob, dev_root); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"srv_app_dev\": "); b_jstr(&ob, dev_srv); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"etc_tributary_dev\": "); b_jstr(&ob, dev_etc); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"expr_dev\": "); b_jstr(&ob, dev_expr); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"config_dev\": "); b_jstr(&ob, dev_cfg); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"ro_enforced\": "); b_puts(&ob, ro_enforced ? "true" : "false"); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"shared_mmap_refused\": "); b_puts(&ob, shared_mmap_refused ? "true" : "false"); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"shared_mmap_errno\": "); b_ll(&ob, (long long)shared_mmap_errno); b_puts(&ob, ",\n");

    b_puts(&ob, "  \"block_devices\": [");
    DIR *bd = opendir("/sys/block");
    int bfirst = 1;
    if (bd) {
        struct dirent *de;
        while ((de = readdir(bd)) != NULL) {
            if (de->d_name[0] == '.') continue;
            if (strncmp(de->d_name, "vd", 2) != 0 && strncmp(de->d_name, "sd", 2) != 0 &&
                strncmp(de->d_name, "pmem", 4) != 0 && strncmp(de->d_name, "nvme", 4) != 0 &&
                strncmp(de->d_name, "loop", 4) != 0) continue;
            char dp[320], sp[320], dv[32] = "", sv[64] = "";
            path_join3(dp, sizeof(dp), "/sys/block/", de->d_name, "/dev");
            path_join3(sp, sizeof(sp), "/sys/block/", de->d_name, "/size");
            read_all_text(dp, dv, sizeof(dv)); trim_inplace(dv);
            read_all_text(sp, sv, sizeof(sv)); trim_inplace(sv);
            long long secs_ll = 0;
            parse_ll(sv, &secs_ll);
            unsigned long long secs = secs_ll > 0 ? (unsigned long long)secs_ll : 0ULL;
            if (strncmp(de->d_name, "loop", 4) == 0 && secs == 0) continue;
            if (!bfirst) b_puts(&ob, ", ");
            bfirst = 0;
            b_puts(&ob, "{\"name\": "); b_jstr(&ob, de->d_name);
            b_puts(&ob, ", \"dev\": "); b_jstr(&ob, dv);
            b_puts(&ob, ", \"bytes\": "); b_ull(&ob, secs * 512ULL);
            b_putc(&ob, '}');
        }
        closedir(bd);
    }
    b_puts(&ob, "],\n");

    b_puts(&ob, "  \"observed_payload\": {\n");
    for (int i = 0; i < fcnt; i++) {
        struct stat st;
        char fsha[65] = "", fdev[32] = "-1:-1";
        lstat(g_files[i].full, &st);
        sha256_file(g_files[i].full, fsha);
        fmt_mm(fdev, major(st.st_dev), minor(st.st_dev));
        b_puts(&ob, "    "); b_jstr(&ob, g_files[i].rel);
        b_puts(&ob, ": {\"size\": "); b_ll(&ob, (long long)st.st_size);
        b_puts(&ob, ", \"mode\": "); b_ull(&ob, (unsigned long long)(st.st_mode & 07777));
        b_puts(&ob, ", \"uid\": "); b_ull(&ob, (unsigned long long)st.st_uid);
        b_puts(&ob, ", \"gid\": "); b_ull(&ob, (unsigned long long)st.st_gid);
        b_puts(&ob, ", \"dev\": "); b_jstr(&ob, fdev);
        b_puts(&ob, ", \"sha256\": "); b_jstr(&ob, fsha);
        b_puts(&ob, (i + 1 < fcnt) ? "},\n" : "}\n");
    }
    b_puts(&ob, "  },\n");

    b_puts(&ob, "  \"app_ok\": "); b_puts(&ob, app_ok ? "true" : "false"); b_puts(&ob, ",\n");
    b_puts(&ob, "  \"exit_status\": "); b_ll(&ob, (long long)exit_status); b_puts(&ob, ",\n");
    if (app_ok) {
        b_puts(&ob, "  \"app_result\": {\"module\": "); b_jstr(&ob, mod_name);
        b_puts(&ob, ", \"config_file\": "); b_jstr(&ob, cfg_file);
        b_puts(&ob, ", \"label\": "); b_jstr(&ob, label_val);
        b_puts(&ob, ", \"input\": "); b_ll(&ob, input_val);
        b_puts(&ob, ", \"factor\": "); b_ll(&ob, factor_val);
        b_puts(&ob, ", \"result\": "); b_ll(&ob, app_result);
        b_puts(&ob, ", \"obsolete_absent\": "); b_puts(&ob, obsolete_absent ? "true" : "false");
        b_puts(&ob, "},\n");
    } else {
        b_puts(&ob, "  \"app_result\": null,\n");
    }
    b_puts(&ob, "  \"app_error\": "); b_jstr(&ob, app_err); b_puts(&ob, "\n");
    b_puts(&ob, "}\nM12_BOOT_RECORD_END\n");

    write_all(1, g_rec_buf, ob.len);
    sync();

    if (is_pid1) {
        for (int rep = 0; rep < 8; rep++) {
            sleep(2);
            write_all(1, g_rec_buf, ob.len);
        }
        reboot(RB_POWER_OFF);
        for (;;) pause();
    }
    return exit_status;
}

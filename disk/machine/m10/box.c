/* Static self-contained PID-1 launcher + embedded Lua 5.4.8 for M10 ("Boot the Merge").
 * Built with: musl-gcc -Os -s -static -Ilua-5.4.8/src box.c liblua.a -lm -o box
 * Zero dynamic libraries, zero host binds, zero expected-output arguments.
 */
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/sysmacros.h>
#include <sys/utsname.h>
#include <unistd.h>

#include "lua.h"
#include "lauxlib.h"
#include "lualib.h"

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
    for (int i = 0; i < 8; i++) {
        for (int j = 7; j >= 0; j--)
            out_hex[i*8 + (7 - j)] = hex[(ctx->state[i] >> (j * 4)) & 0xf];
    }
    out_hex[64] = '\0';
}

/* ---- Lua host helpers (read-only OS introspection) ---- */
static int l_sha256_file(lua_State *L) {
    const char *path = luaL_checkstring(L, 1);
    FILE *f = fopen(path, "rb");
    if (!f) { lua_pushnil(L); lua_pushstring(L, strerror(errno)); return 2; }
    sha256_ctx ctx; sha256_init(&ctx);
    uint8_t buf[8192];
    size_t n;
    while ((n = fread(buf, 1, sizeof(buf), f)) > 0) sha256_update(&ctx, buf, n);
    int err = ferror(f);
    fclose(f);
    if (err) { lua_pushnil(L); lua_pushstring(L, "read error"); return 2; }
    char hex[65];
    sha256_final_hex(&ctx, hex);
    lua_pushstring(L, hex);
    return 1;
}

static int l_stat_path(lua_State *L) {
    const char *path = luaL_checkstring(L, 1);
    struct stat st;
    if (lstat(path, &st) != 0) { lua_pushnil(L); lua_pushinteger(L, errno); return 2; }
    lua_newtable(L);
    const char *kind = S_ISDIR(st.st_mode) ? "dir" : (S_ISREG(st.st_mode) ? "file" : (S_ISLNK(st.st_mode) ? "symlink" : "other"));
    lua_pushstring(L, kind); lua_setfield(L, -2, "kind");
    lua_pushinteger(L, (lua_Integer)(st.st_mode & 07777)); lua_setfield(L, -2, "mode");
    lua_pushinteger(L, (lua_Integer)st.st_uid); lua_setfield(L, -2, "uid");
    lua_pushinteger(L, (lua_Integer)st.st_gid); lua_setfield(L, -2, "gid");
    lua_pushinteger(L, (lua_Integer)st.st_size); lua_setfield(L, -2, "size");
    lua_pushinteger(L, (lua_Integer)major(st.st_dev)); lua_setfield(L, -2, "dev_major");
    lua_pushinteger(L, (lua_Integer)minor(st.st_dev)); lua_setfield(L, -2, "dev_minor");
    lua_pushinteger(L, (lua_Integer)st.st_ino); lua_setfield(L, -2, "ino");
    return 1;
}

static int l_list_dir(lua_State *L) {
    const char *path = luaL_checkstring(L, 1);
    DIR *d = opendir(path);
    if (!d) { lua_pushnil(L); lua_pushinteger(L, errno); return 2; }
    lua_newtable(L);
    int idx = 1;
    struct dirent *ent;
    while ((ent = readdir(d)) != NULL) {
        if (!strcmp(ent->d_name, ".") || !strcmp(ent->d_name, "..")) continue;
        lua_pushstring(L, ent->d_name);
        lua_rawseti(L, -2, idx++);
    }
    closedir(d);
    return 1;
}

static int l_uname(lua_State *L) {
    struct utsname u;
    memset(&u, 0, sizeof(u));
    uname(&u);
    lua_newtable(L);
    lua_pushstring(L, u.sysname); lua_setfield(L, -2, "sysname");
    lua_pushstring(L, u.release); lua_setfield(L, -2, "release");
    lua_pushstring(L, u.machine); lua_setfield(L, -2, "machine");
    return 1;
}

static int l_getpid(lua_State *L) {
    lua_pushinteger(L, (lua_Integer)getpid());
    return 1;
}

static int l_getppid(lua_State *L) {
    lua_pushinteger(L, (lua_Integer)getppid());
    return 1;
}

static int l_sync(lua_State *L) {
    (void)L;
    sync();
    return 0;
}

static volatile sig_atomic_t stop_requested = 0;
static void on_term(int sig) { (void)sig; stop_requested = 1; }

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: /box selftest|selftest-once\n");
        return 2;
    }
    if (strcmp(argv[1], "selftest") != 0 && strcmp(argv[1], "selftest-once") != 0) {
        fprintf(stderr, "unsupported command: %s\n", argv[1]);
        return 2;
    }
    /* Strict guard: reject any extra arguments so expected outputs/code/scripts cannot be injected! */
    if (argc != 2) {
        fprintf(stderr, "extra startup arguments forbidden\n");
        return 2;
    }

    lua_State *L = luaL_newstate();
    luaL_openlibs(L);

    lua_newtable(L);
    lua_pushcfunction(L, l_sha256_file); lua_setfield(L, -2, "sha256_file");
    lua_pushcfunction(L, l_stat_path);   lua_setfield(L, -2, "stat_path");
    lua_pushcfunction(L, l_list_dir);    lua_setfield(L, -2, "list_dir");
    lua_pushcfunction(L, l_uname);       lua_setfield(L, -2, "uname");
    lua_pushcfunction(L, l_getpid);      lua_setfield(L, -2, "getpid");
    lua_pushcfunction(L, l_getppid);     lua_setfield(L, -2, "getppid");
    lua_pushcfunction(L, l_sync);        lua_setfield(L, -2, "sync");
    lua_setglobal(L, "m10_host");

    int rc = 0;
    if (luaL_dofile(L, "/opt/m10/runner.lua")) {
        fprintf(stderr, "runner error: %s\n", lua_tostring(L, -1));
        rc = 4;
    } else if (lua_isinteger(L, -1)) {
        rc = (int)lua_tointeger(L, -1);
    }
    lua_close(L);
    fflush(stdout);
    fflush(stderr);
    sync();

    /* On Virtax cold boot ("selftest"), stay alive cleanly for read-only log & metadata collection
     * until controller stops the machine (matching M1's hold behavior whether PID 1 or child of
     * Virtax's guest init). In "selftest-once" (local smoke test), exit immediately with rc. */
    if (strcmp(argv[1], "selftest") == 0) {
        signal(SIGTERM, on_term);
        signal(SIGINT, on_term);
        for (int i = 0; i < 600 && !stop_requested; i++) sleep(1);
    }
    return rc;
}

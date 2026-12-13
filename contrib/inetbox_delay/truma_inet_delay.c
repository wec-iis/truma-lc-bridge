/*
 * truma_inet_delay.c – LD_PRELOAD-Zusatz für bluetoothd (Venus OS), nur für den Test mit der iNet Box.
 *
 * Problem (docs/HEIZUNG-MACHBARKEIT.md, Abschnitt 2b): Ist die iNet Box gekoppelt, verlangt BlueZ 5.72 beim
 * Verbindungsaufbau sofort die Verschlüsselung („Elevating security level since LTK is available“,
 * src/device.c). Die Box bricht dann nach etwa 0,25 s ab. Dieser Zusatz hält genau diese Anforderung für
 * genau eine Gegenstelle 800 ms zurück und gibt sie dann unverändert an die C-Bibliothek weiter.
 *
 * Wirkt nur, wenn alle Bedingungen erfüllt sind:
 *   setsockopt(SOL_BLUETOOTH, BT_SECURITY) mit Stufe >= MEDIUM, L2CAP-Socket mit CID 4 (ATT),
 *   Gegenstelle = TRUMA_INET_ADDRESS, aktuelle Stufe < MEDIUM.
 * Alles andere läuft unverändert durch. Keine Schlüssel werden gelesen oder geändert.
 *
 * Umgebung: TRUMA_INET_ADDRESS=AA:BB:CC:DD:EE:FF (Pflicht), TRUMA_INET_DELAY_MS (Standard 800, max. 2000),
 *           TRUMA_INET_LOG=/pfad/datei (optional, eine Zeile je Verzögerung).
 *
 * Idee nach Lorilonlon/truma-home-assistant-bridge, truma_bluetooth_compat (MIT); eigenständig geschrieben.
 * Bewusst ohne System-Header, damit es ohne ARM-Sysroot gebaut werden kann (siehe build.sh).
 * SPDX-License-Identifier: GPL-3.0-or-later
 */

typedef unsigned int socklen_t;
typedef unsigned char u8;
typedef unsigned short u16;

#define SOL_BLUETOOTH 274
#define BT_SECURITY 4
#define BT_SECURITY_MEDIUM 2
#define AF_BLUETOOTH 31
#define ATT_CID 4
#define EINTR 4
#define ENOSYS 38
#define O_WRONLY 01
#define O_CREAT 0100
#define O_APPEND 02000
#define RTLD_NEXT ((void *)-1l)

struct bt_security { u8 level; u8 key_size; };
struct sockaddr_l2 {            /* Layout wie <bluetooth/l2cap.h> und Kernel, 14 Byte */
    u16 l2_family;
    u16 l2_psm;
    u8 l2_bdaddr[6];            /* little endian, also umgekehrte Reihenfolge */
    u16 l2_cid;
    u8 l2_bdaddr_type;
} __attribute__((packed));
struct timespec { long tv_sec; long tv_nsec; };

extern void *dlsym(void *handle, const char *symbol);
extern int getpeername(int fd, void *addr, socklen_t *len);
extern int getsockopt(int fd, int level, int opt, void *val, socklen_t *len);
extern int nanosleep(const struct timespec *req, struct timespec *rem);
extern int *__errno_location(void);
extern char *getenv(const char *name);
extern int open(const char *path, int flags, ...);
extern long write(int fd, const void *buf, unsigned long n);
extern int close(int fd);
extern long time(long *t);

typedef int (*setsockopt_fn)(int, int, int, const void *, socklen_t);

static u8 target[6];
static int target_valid;
static long delay_ms = 800;
static const char *log_path;
static setsockopt_fn real_setsockopt;

static int hexval(char c)
{
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    return -1;
}

/* Getrennt testbar: "AA:BB:CC:DD:EE:FF" -> out[] little endian. 0 bei Erfolg. */
int truma_parse_mac(const char *s, u8 out[6])
{
    int i;
    if (!s) return -1;
    for (i = 0; i < 6; i++) {
        int a = hexval(s[i * 3]), b = (a < 0) ? -1 : hexval(s[i * 3 + 1]);
        char sep = s[i * 3 + 2];
        if (a < 0 || b < 0) return -1;
        if (i < 5 && sep != ':') return -1;
        if (i == 5 && sep != '\0') return -1;
        out[5 - i] = (u8)((a << 4) | b);
    }
    return 0;
}

__attribute__((constructor)) static void truma_init(void)
{
    const char *d = getenv("TRUMA_INET_DELAY_MS");
    target_valid = truma_parse_mac(getenv("TRUMA_INET_ADDRESS"), target) == 0;
    if (d) {
        long v = 0;
        for (; *d >= '0' && *d <= '9'; d++) v = v * 10 + (*d - '0');
        if (*d == '\0' && v > 0 && v <= 2000) delay_ms = v;
    }
    log_path = getenv("TRUMA_INET_LOG");
}

static void log_delay(void)
{
    static const char hex[] = "0123456789ABCDEF";
    char line[64];
    int fd, n = 0, i;
    long t;
    if (!log_path) return;
    fd = open(log_path, O_WRONLY | O_CREAT | O_APPEND, 0644);
    if (fd < 0) return;
    t = time(0);
    { char num[24]; int k = 0; if (t <= 0) num[k++] = '0'; while (t > 0) { num[k++] = (char)('0' + t % 10); t /= 10; }
      while (k > 0) line[n++] = num[--k]; }
    line[n++] = ' ';
    for (i = 5; i >= 0; i--) {
        line[n++] = hex[target[i] >> 4];
        line[n++] = hex[target[i] & 15];
        if (i) line[n++] = ':';
    }
    { const char *m = " delay\n"; while (*m) line[n++] = *m++; }
    write(fd, line, (unsigned long)n);
    close(fd);
}

int setsockopt(int fd, int level, int option, const void *value, socklen_t len)
{
    if (!real_setsockopt) {
        real_setsockopt = (setsockopt_fn)dlsym(RTLD_NEXT, "setsockopt");
        if (!real_setsockopt) { *__errno_location() = ENOSYS; return -1; }
    }
    if (target_valid && level == SOL_BLUETOOTH && option == BT_SECURITY && value &&
        len >= sizeof(struct bt_security) &&
        ((const struct bt_security *)value)->level >= BT_SECURITY_MEDIUM) {
        struct sockaddr_l2 peer;
        struct bt_security cur;
        socklen_t plen = sizeof(peer), clen = sizeof(cur);
        int i, same = 1, saved_errno = *__errno_location();
        for (i = 0; i < (int)sizeof(peer); i++) ((u8 *)&peer)[i] = 0;
        cur.level = 0xff;
        if (getpeername(fd, &peer, &plen) == 0 && plen >= sizeof(peer) && peer.l2_family == AF_BLUETOOTH &&
            peer.l2_cid == ATT_CID) {   /* Venus läuft little endian, btohs entfällt */
            for (i = 0; i < 6; i++) same &= peer.l2_bdaddr[i] == target[i];
            if (same && getsockopt(fd, SOL_BLUETOOTH, BT_SECURITY, &cur, &clen) == 0 &&
                cur.level < BT_SECURITY_MEDIUM) {
                struct timespec ts = { delay_ms / 1000, (delay_ms % 1000) * 1000000L };
                while (nanosleep(&ts, &ts) < 0 && *__errno_location() == EINTR) {}
                log_delay();
            }
        }
        *__errno_location() = saved_errno;
    }
    return real_setsockopt(fd, level, option, value, len);
}

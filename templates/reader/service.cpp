#include "reader.hpp"

#include <cerrno>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <memory>
#include <string>
#include <sys/file.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/xattr.h>
#include <unistd.h>

namespace npay {
static int number(const std::string& path) {
    FILE* f = fopen(path.c_str(), "re");
    check(f != nullptr, Error::io);
    int n = -1;
    bool parsed = fscanf(f, "%d", &n) == 1;
    fclose(f);
    check(parsed && n >= 0 && n <= 65535, Error::io);
    return n;
}

void led(Op op, const Summary& rgb) {
    bool msr = op == Op::ledMsr;
    std::string base = msr ? "/sys/devices/platform/11011000.i2c/i2c-4/4-0065/leds/"
                           : "/sys/devices/platform/11016000.i2c/i2c-5/5-0065/leds/";
    const char* colors[] = {"red", "green", "blue"};
    // npay-light shows its colors on the same LEDs, but only while it can lock the red one. An app's color keeps that lock,
    // also after this function, until an app sets the slot to black.
    static std::unique_ptr<FILE, int (*)(FILE*)> kept[]{{nullptr, fclose}, {nullptr, fclose}};
    auto lock = std::move(kept[msr]);
    auto red = base + colors[0] + (msr ? "_msr/" : "_ic/") + "brightness";
    if (!lock) lock.reset(fopen(red.c_str(), "re"));
    check(lock && flock(fileno(lock.get()), LOCK_EX) == 0, Error::io);
    for (size_t i = 0; i < 3; ++i) {
        auto dir = base + colors[i] + (msr ? "_msr/" : "_ic/");
        auto path = dir + "brightness";
        int max = number(dir + "max_brightness");
        check(max > 0, Error::io);
        int value = (rgb[i] * max + 127) / 255;
        if (number(path) == value) continue;
        int fd = open(path.c_str(), O_WRONLY | O_CLOEXEC | O_NOFOLLOW);
        check(fd >= 0, Error::io);
        char context[96]{}, buf[16];
        int len = snprintf(buf, sizeof(buf), "%d\n", value);
        bool ok = fgetxattr(fd, "security.selinux", context, sizeof(context)-1) > 0 &&
                  strcmp(context, "u:object_r:npay_led:s0") == 0 && write(fd, buf, len) == len;
        int rc = close(fd);
        check(ok && rc == 0, Error::io);
    }
    if (rgb != Summary{}) kept[msr] = std::move(lock);
}

static void serve(int client) {
    std::array<Byte, 5> req{}, out{1, 0, 0, 0, 0};
    try {
        ucred peer{};
        socklen_t size = sizeof(peer);
        // system(1000), shell(2000), and any app UID (10000-19999 in each user). SELinux limits the
        // callers to appdomain and shell; isolated processes (99000+) stay out.
        check(getsockopt(client, SOL_SOCKET, SO_PEERCRED, &peer, &size) == 0, Error::invalid);
        uid_t app = peer.uid % 100000;
        check(peer.uid == 1000 || peer.uid == 2000 || (app >= 10000 && app <= 19999), Error::invalid);
        timeval timeout{2, 0};
        check(setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) == 0, Error::io);
        check(recv(client, req.data(), req.size(), MSG_WAITALL) == ssize_t(req.size()), Error::invalid);
        Op op = Op(req[1]);
        check(req[0] == 1 && op >= Op::identity && op <= Op::recover, Error::invalid);
        if (op == Op::ledMsr || op == Op::ledIc) {
            led(op, {req[2], req[3], req[4]});
        } else {
            check(req[2] == 0 && req[3] == 0 && req[4] == 0, Error::invalid);
            Summary result = inspect(op);
            std::copy(result.begin(), result.end(), out.begin()+2);
        }
    } catch (Error e) { out[1] = Byte(e); }
    send(client, out.data(), out.size(), MSG_NOSIGNAL);
}
} // namespace npay

int main() {
    // init publishes the fd with every non-alphanumeric character of the socket name replaced by '_'.
    const char* socket = getenv("ANDROID_SOCKET_npay_reader");
    if (!socket) return 1;
    char* end = nullptr;
    long fd = strtol(socket, &end, 10);
    if (*end || fd < 3 || fd > INT32_MAX || listen(int(fd), 1) < 0) return 1;
    for (;;) {
        int client = accept4(int(fd), nullptr, nullptr, SOCK_CLOEXEC);
        if (client < 0) {
            if (errno == EINTR) continue;
            return 1;
        }
        npay::serve(client);
        close(client);
    }
}

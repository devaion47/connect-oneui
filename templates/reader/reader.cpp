#include "reader.hpp"

#include <cerrno>
#include <chrono>
#include <cstring>
#include <fcntl.h>
#include <poll.h>
#include <sys/file.h>
#include <sys/ioctl.h>
#include <sys/stat.h>
#include <sys/xattr.h>
#include <termios.h>
#include <thread>
#include <unistd.h>

namespace npay {
using Clock = std::chrono::steady_clock;
using namespace std::chrono_literals;
constexpr char uart[] = "/dev/ttyS1";
constexpr char marker[] = "/data/misc/npay-reader/active";

struct Fd {
    int fd;
    explicit Fd(int value) : fd(value) { check(fd >= 0, Error::io); }
    ~Fd() { close(fd); }
    Fd(const Fd&) = delete;
};

static bool ready(int fd, short event, Clock::time_point deadline) {
    while (Clock::now() < deadline) {
        pollfd p{fd, event, 0};
        auto ms = std::chrono::ceil<std::chrono::milliseconds>(deadline - Clock::now());
        int rc = poll(&p, 1, int(ms.count()));
        if (rc < 0 && errno == EINTR) continue;
        check(rc >= 0 && !(p.revents & (POLLERR | POLLHUP | POLLNVAL)), Error::io);
        return rc > 0 && (p.revents & event);
    }
    return false;
}

class Port {
    Fd file{open(uart, O_RDWR | O_NONBLOCK | O_NOCTTY | O_NOFOLLOW | O_CLOEXEC)};
    termios original{};
    bool configured = false;
public:
    Port() {
        struct stat path{}, node{};
        char label[96]{};
        check(lstat(uart, &path) == 0 && fstat(file.fd, &node) == 0 &&
              S_ISCHR(node.st_mode) && node.st_uid == 1000 && node.st_dev == path.st_dev &&
              node.st_ino == path.st_ino && node.st_rdev == path.st_rdev, Error::io);
        check(fgetxattr(file.fd, "security.selinux", label, sizeof(label)-1) > 0 &&
              strcmp(label, "u:object_r:ttyS_device:s0") == 0, Error::io);
        check(flock(file.fd, LOCK_EX | LOCK_NB) == 0, Error::busy);
        check(ioctl(file.fd, TIOCEXCL) == 0, Error::busy);
        try {
            check(tcgetattr(file.fd, &original) == 0, Error::io);
            termios t = original;
            cfmakeraw(&t);
            t.c_cflag &= ~(PARENB | CSTOPB | CRTSCTS | CSIZE);
            t.c_cflag |= CS8 | CLOCAL | CREAD;
            check(cfsetispeed(&t, B115200) == 0 && cfsetospeed(&t, B115200) == 0 &&
                  tcsetattr(file.fd, TCSANOW, &t) == 0, Error::io);
            configured = true;
        } catch (...) {
            ioctl(file.fd, TIOCNXCL);
            throw;
        }
    }
    void restore() {
        if (configured) {
            check(tcsetattr(file.fd, TCSANOW, &original) == 0, Error::recovery);
            configured = false;
        }
    }
    ~Port() {
        if (configured) tcsetattr(file.fd, TCSANOW, &original);
        ioctl(file.fd, TIOCNXCL);
    }
    void quiet() {
        Scratch stale;
        size_t total = 0;
        auto end = Clock::now() + 500ms;
        while (Clock::now() + 100ms <= end) {
            if (!ready(file.fd, POLLIN, Clock::now() + 100ms)) return;
            ssize_t n = read(file.fd, stale.data.data(), 513 - total);
            if (n < 0 && (errno == EAGAIN || errno == EINTR)) continue;
            check(n > 0 && total + size_t(n) <= 512, Error::io);
            total += size_t(n);
        }
        throw Error::timeout;
    }
    void transfer(Byte* dst, const Byte* src, size_t n, Clock::time_point end) {
        size_t done = 0;
        while (done < n) {
            check(ready(file.fd, dst ? POLLIN : POLLOUT, end), Error::timeout);
            ssize_t count = dst ? read(file.fd, dst + done, n - done)
                                : write(file.fd, src + done, n - done);
            if (count < 0 && (errno == EAGAIN || errno == EINTR)) continue;
            check(count > 0, Error::io);
            done += size_t(count);
        }
    }
    void send(const char* token) {
        transfer(nullptr, reinterpret_cast<const Byte*>(token), strlen(token), Clock::now()+1s);
    }
    Identity identify() {
        quiet();
        const Byte fd33[]{2, 0xfd, 0, 1, 0x33, 0xcd};
        Scratch reply;
        auto* b = reply.data.data();
        auto end = Clock::now()+2s;
        transfer(nullptr, fd33, sizeof(fd33), end);
        transfer(b, nullptr, 1, end);
        if (b[0] == 6) transfer(b, nullptr, 1, end);
        transfer(b+1, nullptr, 3, end);
        check(b[0] == 2 && b[1] == 0xfd && bcd(b[2])*100+bcd(b[3]) == 26, Error::identity);
        transfer(b+4, nullptr, 27, end);
        return identity(b, 31);
    }
    size_t exchange(Byte& seq, Byte cmd, Byte sub, Scratch& reply, Clock::time_point end) {
        Bytes req = request(seq++, cmd, sub);
        transfer(nullptr, req.data(), req.size(), end);
        Byte* b = reply.data.data();
        transfer(b, nullptr, 9, end);
        size_t n = payloadSize(b, cmd);
        check(n > 0 && n <= reply.data.size()-12);
        transfer(b+9, nullptr, n+3, end);
        frame(b, n+12, cmd);
        check(b[9] == 0);
        return n;
    }
};

static Summary test(Port& port, Op op, Byte& seq) {
    Scratch reply;
    const Byte* p = reply.data.data()+9;
    if (op == Op::msr) {
        check(port.exchange(seq, 0xea, 2, reply, Clock::now()+1s) == 1);
        auto end = Clock::now()+5s;
        for (int attempt = 0; attempt < 34 && Clock::now() < end; ++attempt) {
            size_t n = port.exchange(seq, 0xea, 1, reply, std::min(end, Clock::now()+1s));
            Summary sizes = tracks(p+1, n-1);
            if (sizes != Summary{}) return sizes;
            std::this_thread::sleep_until(std::min(end, Clock::now()+150ms));
        }
        throw Error::timeout;
    }
    Summary result{};
    Byte cmd = op == Op::rf ? 0xe6 : 0xe9;
    Byte sub = op == Op::rf ? 1 : 2;
    // OFF is attempted even if the ON response is lost.
    Error failure{};
    try {
        size_t n = port.exchange(seq, cmd, sub, reply, Clock::now()+2s);
        check(n >= 3 && p[1] == sub);
        if (op == Op::rf) {
            check(n == 3 && (p[2] == 1 || p[2] == 2 || p[2] == 4));
            result[0] = p[2];
        } else {
            atr(p+2, n-2);
            result[0] = Byte(n-2);
        }
    } catch (Error e) { failure = e; }
    check(port.exchange(seq, cmd, 3, reply, Clock::now()+1s) == 2 && p[1] == 3);
    if (failure != Error{}) throw failure;
    return result;
}

Summary inspect(Op op) {
    if (op == Op::recover || op == Op::identity) {
        Port port;
        const Identity id = port.identify();
        port.restore();
        if (op == Op::identity) return {id.model, Byte(id.build >> 8), Byte(id.build & 0xff)};
        check(unlink(marker) == 0 || errno == ENOENT, Error::recovery);
        return {};
    }

    Summary result{};
    Error failure{};
    {
        Port port;
        struct stat st{};
        check(lstat(marker, &st) < 0 && errno == ENOENT, Error::recovery);
        port.identify();
        Fd active(open(marker, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600));
        Byte seq = 1;
        try {
            port.send("@@@2777@@@");
            std::this_thread::sleep_for(300ms);
            result = test(port, op, seq);
        } catch (Error e) { failure = e; }
        try {
            port.send("@@@2778@@@");
            // The token has to leave the UART at 115200 before the original line settings return.
            // Restoring them at once cuts it short and the module stays in factory mode.
            std::this_thread::sleep_for(300ms);
            port.restore();
        } catch (Error) { throw Error::recovery; }
    }
    std::this_thread::sleep_for(300ms);
    try {
        Port fresh;
        fresh.identify();
        fresh.restore();
        check(unlink(marker) == 0, Error::recovery);
    } catch (Error) { throw Error::recovery; }
    if (failure != Error{}) throw failure;
    return result;
}
} // namespace npay

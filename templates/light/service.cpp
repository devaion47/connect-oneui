// npay-light: lights the two card slots the way Settings > LED lighting says. The app only sends the settings. This service
// keeps them and draws the effects, so the light goes on without the app.
#include "light.hpp"

#include <chrono>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <fcntl.h>
#include <string>
#include <sys/file.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/system_properties.h>
#include <sys/time.h>
#include <unistd.h>

namespace npay::light {
namespace {
using Clock = std::chrono::steady_clock;
using namespace std::chrono_literals;
using Message = std::array<Byte, 19>;  // {1, op, settings} and {1, status, settings or colors}
enum class Op : Byte { get = 1, tryOut, save, watch };
enum class Status : Byte { ok, io = 1, invalid = 6 };  // the numbers of npay-reader
constexpr char kFile[] = "/data/misc/npay-light/settings";
constexpr char kDraft[] = "/data/misc/npay-light/settings.new";

// The three LEDs of one card slot. npay-reader shows the colors of apps on the same LEDs, and those come first.
class Slot {
    std::array<int, 3> files{}, limits{};

    static int number(int file) {
        char text[16]{};
        return pread(file, text, sizeof(text) - 1, 0) > 0 ? atoi(text) : -1;
    }

    bool update(const Rgb& want) {
        std::array<int, 3> now{};
        for (int i = 0; i < 3; ++i) if ((now[i] = number(files[i])) < 0 || limits[i] <= 0) return false;
        for (int i = 0; i < 3; ++i) {
            shown[i] = Byte(std::lround(255 * (theirs ? seen(now[i], limits[i]) : want[i])));
            const int value = led(want[i], limits[i]);
            if (theirs || value == now[i]) continue;  // each write is slow: the driver talks to the LED chip
            const std::string text = std::to_string(value) + "\n";
            if (pwrite(files[i], text.data(), text.size(), 0) != ssize_t(text.size())) return false;
        }
        return true;
    }

public:
    std::array<Byte, 3> shown{};  // the color on the LEDs as a screen shows it
    bool theirs = false;          // an app has the slot

    Slot(const std::string& leds, const std::string& slot) {
        const char* colors[]{"red", "green", "blue"};
        for (int i = 0; i < 3; ++i) {
            const std::string folder = leds + colors[i] + slot;
            files[i] = open((folder + "/brightness").c_str(), O_RDWR | O_CLOEXEC);
            const int limit = open((folder + "/max_brightness").c_str(), O_RDONLY | O_CLOEXEC);
            limits[i] = number(limit);
            close(limit);
        }
    }

    // Shows a color, if no app has the slot. npay-reader takes the same lock for the color of an app and keeps it until the
    // app switches the color off.
    bool show(const Rgb& want) {
        theirs = flock(files[0], LOCK_EX | LOCK_NB) != 0;
        const bool ok = update(want);
        flock(files[0], LOCK_UN);
        return ok;
    }
};

Settings load() {
    Settings s;
    Byte more;
    const int file = open(kFile, O_RDONLY | O_CLOEXEC);
    const bool ok = read(file, &s, sizeof(s)) == ssize_t(sizeof(s)) && read(file, &more, 1) == 0 && valid(s);
    close(file);
    return ok ? s : Settings{};
}

bool store(const Settings& s) {
    const int file = open(kDraft, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
    const bool ok = write(file, &s, sizeof(s)) == ssize_t(sizeof(s)) && fsync(file) == 0;
    return close(file) == 0 && ok && rename(kDraft, kFile) == 0;
}

bool screenOn() {
    char state[PROP_VALUE_MAX]{};
    return __system_property_get("debug.tracing.screen_state", state) == 0 || strcmp(state, "2") == 0;
}

int minuteOfDay() {
    const time_t now = time(nullptr);
    tm local{};
    localtime_r(&now, &local);
    return local.tm_hour * 60 + local.tm_min;
}

// system(1000), shell(2000), and any app UID (10000-19999 in each user), as in npay-reader. SELinux lets only privileged
// apps and shell connect.
bool trusted(int client) {
    ucred peer{};
    socklen_t size = sizeof(peer);
    if (getsockopt(client, SOL_SOCKET, SO_PEERCRED, &peer, &size) != 0) return false;
    const uid_t app = peer.uid % 100000;
    return peer.uid == 1000 || peer.uid == 2000 || (app >= 10000 && app <= 19999);
}

class Light {
    Settings settings = load(), stored = settings;
    std::array<Slot, 2> slots{Slot{"/sys/devices/platform/11011000.i2c/i2c-4/4-0065/leds/", "_msr"},
                              Slot{"/sys/devices/platform/11016000.i2c/i2c-5/5-0065/leds/", "_ic"}};
    int effect = -1;   // what is running, -1 while the light is off
    double turns = 0;  // the rounds it has made
    Clock::time_point drawn{}, watched{};  // the last frame, and until when an app looks at the light

    // Does what a request asks for. A wrong one changes nothing.
    bool take(const Message& in) {
        if (in[0] != 1) return false;
        Settings asked;
        memcpy(&asked, &in[2], sizeof(asked));
        const bool empty = std::all_of(in.begin() + 2, in.end(), [](Byte b) { return b == 0; });
        switch (Op(in[1])) {
        case Op::get:
            return empty;
        case Op::watch:
            if (empty) watched = Clock::now() + 2s;
            return empty;
        case Op::tryOut:
        case Op::save:
            if (valid(asked)) settings = asked;
            return valid(asked);
        }
        return false;
    }

public:
    // Draws one frame. The rounds are counted, not worked out from the time: another speed goes on from where the light is.
    bool draw() {
        const auto now = Clock::now();
        // An app that looks at the light sees it also when it would be off now.
        const bool on = settings.on && (now < watched || allowed(settings, screenOn(), minuteOfDay()));
        const std::chrono::duration<double> passed = now - drawn;
        turns = on && effect == settings.effect ? turns + passed.count() / period(settings) : 0;
        effect = on ? settings.effect : -1;
        drawn = now;
        bool ok = true;
        for (int zone : {0, 1}) ok &= slots[zone].show(on ? shade(settings, zone, turns) : Rgb{});
        return ok;
    }

    // How long this frame may stay. A light that stands still looks for the screen, the night and other apps twice a second.
    // One that is switched off waits for the next request. There is no wake lock for when the screen is off: the kernel of
    // this device always holds one, because its charger driver waits for a chip that the board does not have.
    const timespec* wait() const {
        static constexpr timespec moving{0, 50'000'000}, still{0, 500'000'000};
        return !settings.on ? nullptr : effect > int(Effect::steady) ? &moving : &still;
    }

    void serve(int client) {
        const timeval limit{0, 100'000};  // an app that says nothing holds up two frames
        setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof(limit));
        setsockopt(client, SOL_SOCKET, SO_SNDTIMEO, &limit, sizeof(limit));
        Message in{}, out{1, Byte(Status::invalid)};
        const bool good = trusted(client) &&
                          recv(client, in.data(), in.size(), MSG_WAITALL) == ssize_t(in.size()) && take(in);
        bool ok = draw();  // for every request, so that many of them do not stop the light
        if (good) {
            const Op op = Op(in[1]);
            if (op == Op::save && memcmp(&settings, &stored, sizeof(settings)) != 0) {
                if (store(settings)) stored = settings;
                else ok = false;
            }
            out[1] = Byte(ok || op == Op::get ? Status::ok : Status::io);
            if (op == Op::watch) {
                for (int zone : {0, 1}) {
                    std::copy(slots[zone].shown.begin(), slots[zone].shown.end(), &out[2 + 3 * zone]);
                    out[8] |= Byte(slots[zone].theirs << zone);
                }
            } else {
                memcpy(&out[2], &settings, sizeof(settings));
            }
        }
        send(client, out.data(), out.size(), MSG_NOSIGNAL);
    }

    void off() { for (Slot& slot : slots) slot.show({}); }
};

volatile sig_atomic_t stopped = 0;
} // namespace
} // namespace npay::light

int main() {
    using namespace npay::light;
    // init publishes the fd with every non-alphanumeric character of the socket name replaced by '_'.
    const char* name = getenv("ANDROID_SOCKET_npay_light");
    const int door = name ? atoi(name) : -1;
    if (listen(door, 4) != 0) return 1;

    // init sends SIGTERM when the device turns off or restarts. It gets in only while waiting, not into a frame or a save.
    struct sigaction action {};
    action.sa_handler = [](int) { stopped = 1; };
    sigaction(SIGTERM, &action, nullptr);
    sigset_t term, waiting;
    sigemptyset(&term);
    sigaddset(&term, SIGTERM);
    sigprocmask(SIG_BLOCK, &term, &waiting);

    Light light;
    light.draw();
    while (!stopped) {
        fd_set ready;
        FD_ZERO(&ready);
        FD_SET(door, &ready);
        if (pselect(door + 1, &ready, nullptr, nullptr, light.wait(), &waiting) > 0) {
            const int client = accept(door, nullptr, nullptr);
            light.serve(client);
            close(client);
        } else {
            light.draw();
        }
    }
    light.off();
}

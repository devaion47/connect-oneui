// npay-tap: turns the screen on when the panel is tapped twice, and makes touch more sensitive when the settings ask for it.
//
// The driver of the panel puts the touch chip to sleep with the screen, and its own gesture mode reports nothing. But it does
// not cut the power, and writing 0 to its "suspend" file wakes the chip the way turning the screen on does. So this service
// wakes the chip after the screen went off, looks for a double tap itself and then sends the wake key.
// Settings > Advanced features > Motions and gestures > Double tap to turn on screen switches it.
//
// Settings > Display > Touch sensitivity stands for a screen protector or gloves. The touch chip has a mode for that, too.
#include "tap.hpp"

#include <android/log.h>
#include <cstdio>
#include <cstring>
#include <fcntl.h>
#include <linux/input.h>
#include <poll.h>
#include <string>
#include <sys/inotify.h>
#include <sys/ioctl.h>
#include <sys/system_properties.h>
#include <thread>
#include <unistd.h>

namespace {
using npay::tap::DoubleTap;
using npay::tap::Finger;
constexpr char kPanel[] = "chsc_cap_touch";
constexpr char kSuspend[] = "/proc/touchscreen/chsc_suspend";
constexpr char kGlove[] = "/proc/touchscreen/chsc_glove";
constexpr char kLock[] = "npay-tap";
#define LOG(...) __android_log_print(ANDROID_LOG_INFO, "npay-tap", __VA_ARGS__)

bool put(const char* path, const char* text) {
    const int file = open(path, O_WRONLY | O_CLOEXEC);
    const bool ok = file >= 0 && write(file, text, strlen(text)) == ssize_t(strlen(text));
    if (file >= 0) close(file);
    return ok;
}

// The file says "suspend switch is 1, status is 1." while the chip sleeps.
bool asleep() {
    char text[128]{};
    const int file = open(kSuspend, O_RDONLY | O_CLOEXEC);
    if (file < 0) return false;
    const bool ok = read(file, text, sizeof(text) - 1) > 0;
    close(file);
    return ok && strstr(text, "status is 1") != nullptr;
}

int openPanel() {
    for (int i = 0; i < 32; ++i) {
        const int file = open(("/dev/input/event" + std::to_string(i)).c_str(), O_RDONLY | O_NONBLOCK | O_CLOEXEC);
        if (file < 0) continue;
        char name[64]{};
        if (ioctl(file, EVIOCGNAME(sizeof(name) - 1), name) >= 0 && strcmp(name, kPanel) == 0) return file;
        close(file);
    }
    return -1;
}

void restart(DoubleTap& taps, int panel) {
    std::array<Finger, 10> state{};
    struct { __u32 code; __s32 values[10]; } ask{};
    const auto each = [&](int code, int Finger::*field) {
        ask.code = __u32(code);
        if (ioctl(panel, EVIOCGMTSLOTS(sizeof(ask)), &ask) < 0) return;
        for (size_t i = 0; i < state.size(); ++i) state[i].*field = ask.values[i];
    };
    input_absinfo slot{};
    int slots = 0;
    if (ioctl(panel, EVIOCGABS(ABS_MT_SLOT), &slot) >= 0) slots = slot.maximum + 1;
    each(ABS_MT_TRACKING_ID, &Finger::id);
    each(ABS_MT_POSITION_X, &Finger::x);
    each(ABS_MT_POSITION_Y, &Finger::y);
    for (size_t i = size_t(slots); i < state.size(); ++i) state[i] = {};  // the kernel fills only the slots that exist
    taps.start(state, slot.value);
}

// The state of the screen: 1 is off, 2 is on.
class Screen {
    const prop_info* info = nullptr;
    uint32_t serial = 0;

public:
    bool off() {
        char state[PROP_VALUE_MAX]{};
        return __system_property_get("debug.tracing.screen_state", state) > 0 && strcmp(state, "1") == 0;
    }
    void waitUntil(bool wanted) {
        while (off() != wanted) {
            if (!info && !(info = __system_property_find("debug.tracing.screen_state"))) {
                sleep(5);
                continue;
            }
            const timespec most{5, 0};  // a change between off() and here is seen then at the latest
            __system_property_wait(info, serial, &serial, &most);
        }
    }
};

// A switch of Settings. A switch that was never touched counts as off.
bool enabled(const char* name) {
    FILE* answer = popen((std::string("/system/bin/cmd settings get system ") + name).c_str(), "re");
    if (!answer) return false;
    char text[16]{};
    const bool ok = fgets(text, sizeof(text), answer) && strcmp(text, "1\n") == 0;
    return pclose(answer) == 0 && ok;
}

// Follows the switch for touch sensitivity. The driver keeps the mode when the screen goes off and on.
void followSensitivity() {
    const int changes = inotify_init1(IN_CLOEXEC);
    inotify_add_watch(changes, "/data/system/users/0", IN_MOVED_TO | IN_CLOSE_WRITE);
    alignas(inotify_event) char events[4096];
    bool sensitive = false;  // the chip starts this way
    while (true) {
        const bool wanted = enabled("auto_adjust_touch");
        if (wanted != sensitive) {
            const bool ok = put(kGlove, "o") && put(kGlove, wanted ? "1" : "0");  // the driver takes the mode after an "o"
            LOG("touch sensitivity %s%s", wanted ? "on" : "off", ok ? "" : " failed");
            sensitive = wanted;
        }
        for (bool changed = false; !changed;) {
            const ssize_t size = read(changes, events, sizeof(events));
            if (size <= 0) return;
            for (ssize_t at = 0; at < size;) {
                const auto* event = reinterpret_cast<const inotify_event*>(events + at);
                changed |= event->len > 0 && strcmp(event->name, "settings_system.xml") == 0;
                at += ssize_t(sizeof(*event) + event->len);
            }
        }
    }
}

// Watches the panel until the screen is on again.
void watch(Screen& screen, int panel) {
    DoubleTap taps;
    input_event events[64];
    while (read(panel, events, sizeof(events)) > 0) {}  // what came while the screen was on
    restart(taps, panel);
    while (screen.off()) {
        if (asleep()) {
            if (!put(kSuspend, "0")) LOG("cannot wake the touch chip");
            else LOG("touch chip is awake");
            restart(taps, panel);
        }
        pollfd ready{panel, POLLIN, 0};
        if (poll(&ready, 1, 500) <= 0) continue;
        if (ready.revents & (POLLERR | POLLHUP)) return;
        const ssize_t size = read(panel, events, sizeof(events));
        for (ssize_t i = 0; i < size / ssize_t(sizeof(events[0])); ++i) {
            const input_event& e = events[i];
            if (e.type == EV_SYN && e.code == SYN_DROPPED) {
                restart(taps, panel);
                break;
            }
            if (!taps.feed(e.type, e.code, e.value, int64_t(e.input_event_sec) * 1000 + e.input_event_usec / 1000)) continue;
            const int result = screen.off() ? system("/system/bin/cmd input keyevent KEYCODE_WAKEUP") : 0;
            LOG("double tap (%d)", result);
            sleep(1);  // the screen needs a moment to turn on
            break;
        }
    }
}
}  // namespace

int main() {
    const int panel = openPanel();
    if (panel < 0 || access(kSuspend, W_OK) != 0) {
        LOG("this device has another touch panel");
        return 0;
    }
    int clock = CLOCK_MONOTONIC;
    ioctl(panel, EVIOCSCLOCKID, &clock);
    if (access(kGlove, W_OK) == 0) std::thread(followSensitivity).detach();
    Screen screen;
    while (true) {
        screen.waitUntil(true);
        if (enabled("double_tab_to_wake_up")) {
            put("/sys/power/wake_lock", kLock);  // a sleeping kernel would not see the taps. The device always has power.
            watch(screen, panel);
            put("/sys/power/wake_unlock", kLock);
        }
        screen.waitUntil(false);
    }
}

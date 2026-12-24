// npay-display: changes the colors of the screen as Settings > Display > Screen color asks. New colors stay for ten seconds.
// Only when the app says in that time that they were seen and are good are they kept and shown again after a restart (the
// display service of the vendor forgets the white). It also makes the screen warmer at night and follows the light of the
// room, if those are switched on. With the original settings, this service never calls the hardware and never uses the camera.
#include "camera.hpp"
#include "display.hpp"

#include <android/binder_ibinder.h>
#include <android/binder_parcel.h>
#include <android/binder_status.h>
#include <android/log.h>
#include <csignal>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <ctime>
#include <dlfcn.h>
#include <fcntl.h>
#include <initializer_list>
#include <sys/select.h>
#include <sys/socket.h>
#include <sys/system_properties.h>
#include <sys/time.h>
#include <thread>
#include <unistd.h>

namespace npay::display {
namespace {
// {1, op, settings, 0, 0, 0} and {1, status, settings, seconds until the trial ends, room, shift + 100}
using Message = std::array<Byte, 2 + sizeof(Settings) + 3>;
enum class Op : Byte { get = 1, tryOut, keep, undo };
enum class Status : Byte { ok, io = 1, invalid = 6 };  // the numbers of npay-reader
enum class Room : Byte { unknown, looking, known, failed };  // what the camera has found out
constexpr char kFile[] = "/data/misc/npay-display/white";
constexpr char kDraft[] = "/data/misc/npay-display/white.new";
constexpr const char* kLongFiles[] = {"/data/misc/npay-display/look", "/data/misc/npay-display/colors"};  // with three more bytes in front, from the versions that had color styles
constexpr char kOldFile[] = "/data/misc/npay-display/warmth";  // one byte, from the version that had only the warmth
constexpr char kModeFile[] = "/data/misc/npay-display/mode";   // from those versions: the display service still remembers a style
// The camera service takes its first callers after this.
bool isStarted() {
    char value[PROP_VALUE_MAX]{};
    return __system_property_get("sys.boot_completed", value) > 0 && value[0] == '1';
}
constexpr int64_t kLookMs = 5 * 60'000, kCheckMs = 30'000;
#define LOG(...) __android_log_print(ANDROID_LOG_INFO, "npay-display", __VA_ARGS__)

// The picture quality service of the vendor. The numbers are those of its frozen AIDL interface.
class Hardware {
    static constexpr char kInterface[] = "vendor.mediatek.hardware.pq_aidl.IPictureQuality_AIDL";
    static constexpr char kInstance[] = "vendor.mediatek.hardware.pq_aidl.IPictureQuality_AIDL/default";
    static constexpr transaction_code_t kSetRgbGain = 62, kSetMode = 88;
    // In how many frames the service blends into the new colors: a choice at once, the night and the room slowly. It multiplies this with the values of its registers in 32
    // bits, so a huge number overflows: all colors become 0 and the screen stays black.
    static constexpr int kFrames = 16, kSlowFrames = 180;
    AIBinder* service = nullptr;
    bool isModeOriginal = access(kModeFile, F_OK) != 0;

    bool connect() {
        if (service) return true;
        // The NDK has no header for this function, but every system has it.
        static const auto find = reinterpret_cast<AIBinder* (*)(const char*)>(dlsym(RTLD_DEFAULT, "AServiceManager_checkService"));
        static const AIBinder_Class* type = AIBinder_Class_define(
                kInterface, [](void* data) { return data; }, [](void*) {},
                [](AIBinder*, transaction_code_t, const AParcel*, AParcel*) -> binder_status_t { return STATUS_UNKNOWN_TRANSACTION; });
        service = find && type ? find(kInstance) : nullptr;
        if (service && !AIBinder_associateClass(service, type)) drop();
        return service != nullptr;
    }

    void drop() {
        AIBinder_decStrong(service);
        service = nullptr;
    }

    bool call(transaction_code_t code, std::initializer_list<int> values) {
        AParcel *in = nullptr, *out = nullptr;
        binder_status_t status = AIBinder_prepareTransaction(service, &in);
        for (int value : values) if (status == STATUS_OK) status = AParcel_writeInt32(in, value);
        if (status == STATUS_OK) status = AIBinder_transact(service, code, &in, &out, 0);
        else AParcel_delete(in);
        int32_t result = -1;
        AStatus* answer = nullptr;
        if (status == STATUS_OK) status = AParcel_readStatusHeader(out, &answer);
        if (status == STATUS_OK && AStatus_isOk(answer)) AParcel_readInt32(out, &result);
        AStatus_delete(answer);
        AParcel_delete(out);
        if (result != 0) LOG("call %u failed (%d, %d)", code, status, result);
        return result == 0;
    }

public:
    bool alive() { return service && AIBinder_ping(service) == STATUS_OK; }

    bool show(int warmth, bool slowly) {
        if (service && !alive()) drop();
        if (!connect()) return false;
        const int frames = slowly ? kSlowFrames : kFrames;
        if (!isModeOriginal) {
            isModeOriginal = call(kSetMode, {0, frames});
            if (isModeOriginal) unlink(kModeFile);
        }
        const auto gain = gains(warmth);
        return call(kSetRgbGain, {gain[0], gain[1], gain[2], frames}) && isModeOriginal;
    }

    bool isBehind() const { return !isModeOriginal; }
};

Settings load() {
    Settings s;
    std::array<Byte, 3 + sizeof(s) + 1> data;
    const auto take = [&](const char* path, size_t skipped) {
        const int file = open(path, O_RDONLY | O_CLOEXEC);
        const bool ok = read(file, data.data(), data.size()) == ssize_t(skipped + sizeof(s));
        close(file);
        if (ok) memcpy(&s, &data[skipped], sizeof(s));
        if (ok && valid(s)) return true;
        s = {};
        return false;
    };
    if (take(kFile, 0)) return s;
    for (const char* path : kLongFiles) if (take(path, 3)) return s;
    const int file = open(kOldFile, O_RDONLY | O_CLOEXEC);
    Byte only;
    if (read(file, &only, 1) == 1 && only <= kWarmest) s.warmth = only;
    close(file);
    return s;
}

bool store(const Settings& s) {
    const int file = open(kDraft, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
    const bool ok = write(file, &s, sizeof(s)) == ssize_t(sizeof(s)) && fsync(file) == 0;
    return close(file) == 0 && ok && rename(kDraft, kFile) == 0;
}

bool isScreenOn() {
    char state[PROP_VALUE_MAX]{};
    return __system_property_get("debug.tracing.screen_state", state) == 0 || strcmp(state, "2") == 0;
}

int minuteOfDay() {
    const time_t now = time(nullptr);
    tm local{};
    localtime_r(&now, &local);
    return local.tm_hour * 60 + local.tm_min;
}

int64_t clockMs() {
    timespec now{};
    clock_gettime(CLOCK_MONOTONIC, &now);
    return int64_t(now.tv_sec) * 1000 + now.tv_nsec / 1'000'000;
}

// system(1000), shell(2000), and any app UID, as in npay-light. SELinux lets only privileged apps and shell connect.
bool trusted(int client) {
    ucred peer{};
    socklen_t size = sizeof(peer);
    if (getsockopt(client, SOL_SOCKET, SO_PEERCRED, &peer, &size) != 0) return false;
    const uid_t app = peer.uid % 100000;
    return peer.uid == 1000 || peer.uid == 2000 || (app >= 10000 && app <= 19999);
}

class Display {
    Hardware hardware;
    Choice choice{load()};
    int warmth = kNeutral;             // what the screen shows
    bool behind = hardware.isBehind();  // the screen does not show the choice yet
    int ambient = 0;                   // how much warmer the room makes it
    Room room = Room::unknown;
    int64_t looked = 0;
    int pipe[2]{-1, -1};               // the camera thread writes what it saw

    int wanted() const { return choice.warmth(minuteOfDay(), ambient); }

    bool show(bool slowly = false) {
        const int to = wanted();
        behind = !hardware.show(to, slowly);
        if (!behind) warmth = to;
        return !behind;
    }

    Status change(Op op, const Settings& s) {
        if (op == Op::undo) {
            choice.undo();
            return show() ? Status::ok : Status::io;
        }
        if (!valid(s) || (op == Op::keep && !choice.mayKeep(s))) return Status::invalid;
        const bool isRoomNew = s.ambient && !choice.settings().ambient;
        if (op == Op::tryOut) choice.tryOut(s, clockMs());
        else if (store(s)) choice.keep(s);
        else return Status::io;
        if (!s.ambient) ambient = 0, isAmbientKnown = false, room = room == Room::looking ? room : Room::unknown;
        else if (isRoomNew) looked = 0;
        // Switches alone change nothing on the screen, and then the hardware is left alone.
        if (!behind && op == Op::keep && wanted() == warmth) return Status::ok;
        if (show()) return Status::ok;
        choice.undo();
        show();
        return Status::io;
    }

    void look() {
        room = Room::looking;
        looked = clockMs();
        std::thread([out = pipe[1]] {
            const double ratio = lookAtRoom();
            (void)!write(out, &ratio, sizeof(ratio));
        }).detach();
    }

public:
    Display() { (void)!pipe2(pipe, O_CLOEXEC); }

    int cameraNews() const { return pipe[0]; }

    void takeRoom() {
        double ratio = 0;
        if (read(pipe[0], &ratio, sizeof(ratio)) != ssize_t(sizeof(ratio))) return;
        if (!choice.settings().ambient) {
            room = Room::unknown;
            return;
        }
        // A look that failed leaves the screen as it is.
        if (ratio > 0) ambient = !isAmbientKnown ? shift(ratio) : int(std::lround((ambient + shift(ratio)) / 2.));
        isAmbientKnown |= ratio > 0;
        room = ratio > 0 ? Room::known : Room::failed;
        LOG("room: red/blue %.2f, %+d", ratio, ambient);
    }

    // Ends a trial that nobody confirmed, follows the time and the room, and shows the colors again when the display service
    // has started later or again.
    void keep() {
        const int64_t now = clockMs();
        if (choice.expire(now)) {
            LOG("not confirmed, back to the colors before");
            behind = true;
        }
        const Settings& s = choice.settings();
        if (s.ambient && room != Room::looking && (looked == 0 || now - looked >= kLookMs) && isStarted() && isScreenOn()) look();
        const bool isChanged = warmth != kNeutral;
        if (isChanged && !hardware.alive()) behind = true;
        const bool moves = !choice.trying() && wanted() != warmth;
        if ((behind || moves) && show(!behind)) LOG("warmth %d", warmth);
    }

    // Milliseconds until keep() has something to do, or -1.
    int64_t wait() const {
        const Settings& s = choice.settings();
        if (choice.trying()) return choice.left(clockMs()) + 1;
        if (behind) return 2'000;
        return s.night || s.ambient ? kCheckMs : warmth != kNeutral ? 60'000 : -1;
    }

    void serve(int client) {
        const timeval limit{0, 100'000};
        setsockopt(client, SOL_SOCKET, SO_RCVTIMEO, &limit, sizeof(limit));
        setsockopt(client, SOL_SOCKET, SO_SNDTIMEO, &limit, sizeof(limit));
        Message in{}, out{1, Byte(Status::invalid)};
        if (trusted(client) && recv(client, in.data(), in.size(), MSG_WAITALL) == ssize_t(in.size()) && in[0] == 1) {
            const Op op = Op(in[1]);
            Settings asked;
            memcpy(&asked, &in[2], sizeof(asked));
            if (op == Op::get) out[1] = Byte(Status::ok);
            else if (op == Op::tryOut || op == Op::keep || op == Op::undo) out[1] = Byte(change(op, asked));
            const Settings& now = choice.settings();
            memcpy(&out[2], &now, sizeof(now));
            Byte* more = &out[2 + sizeof(now)];
            more[0] = Byte((choice.left(clockMs()) + 999) / 1000);
            more[1] = Byte(room);
            more[2] = Byte(ambient + 100);
        }
        send(client, out.data(), out.size(), MSG_NOSIGNAL);
    }

private:
    bool isAmbientKnown = false;
};
}  // namespace
}  // namespace npay::display

int main() {
    using namespace npay::display;
    // init publishes the fd with every non-alphanumeric character of the socket name replaced by '_'.
    const char* name = getenv("ANDROID_SOCKET_npay_display");
    const int door = name ? atoi(name) : -1;
    if (listen(door, 4) != 0) return 1;
    startCallbacks();
    static Display display;  // outlives the camera thread
    const int camera = display.cameraNews();
    while (true) {
        display.keep();
        fd_set ready;
        FD_ZERO(&ready);
        FD_SET(door, &ready);
        FD_SET(camera, &ready);
        const int64_t most = display.wait();
        const timespec time{time_t(most / 1000), long(most % 1000 * 1'000'000)};
        if (pselect(std::max(door, camera) + 1, &ready, nullptr, nullptr, most < 0 ? nullptr : &time, nullptr) <= 0) continue;
        if (FD_ISSET(camera, &ready)) display.takeRoom();
        if (!FD_ISSET(door, &ready)) continue;
        const int client = accept(door, nullptr, nullptr);
        display.serve(client);
        close(client);
    }
}

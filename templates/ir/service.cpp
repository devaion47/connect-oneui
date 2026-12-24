// npay-ir: 흑백(IR) 카메라가 열려 있는 동안만 IR LED를 켠다.
// 카메라 가용성 콜백으로 0번이 열리고 닫히는 것을 안다. 시작할 때와 SIGTERM을 받으면 LED를 끈다.
// 갑자기 죽어도 init이 다시 띄우면 먼저 끄고, 콜백 등록 때 오는 지금 상태로 다시 맞춘다.
#include "ir.hpp"

#include <android/log.h>
#include <camera/NdkCameraManager.h>
#include <csignal>
#include <cstring>
#include <dlfcn.h>
#include <fcntl.h>
#include <mutex>
#include <sys/xattr.h>
#include <unistd.h>

namespace {
constexpr const char* kTag = "npay-ir";
// /sys/class/leds/IRled는 장치 폴더로 가는 링크다. 마지막 이름(brightness)은 링크를 따라가지 않고,
// 파일 라벨이 npay_ir_led인지 확인한 뒤에만 쓴다(genfscon이 실제 장치 경로에 붙인다).
constexpr const char* kLed = "/sys/class/leds/IRled/brightness";
constexpr const char* kLabel = "u:object_r:npay_ir_led:s0";

// 시그널 처리기에서도 부르므로 open, fgetxattr, write, close만 쓴다.
bool setLed(bool on) {
    int fd = open(kLed, O_WRONLY | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return false;
    char context[96]{};
    bool ok = fgetxattr(fd, "security.selinux", context, sizeof(context) - 1) > 0 &&
              strcmp(context, kLabel) == 0 && write(fd, on ? "1\n" : "0\n", 2) == 2;
    return close(fd) == 0 && ok;
}

std::mutex gLock;
npay::ir::Led gLed;
ACameraManager* gManager = nullptr;

bool monoPresent() {
    ACameraIdList* list = nullptr;
    if (ACameraManager_getCameraIdList(gManager, &list) != ACAMERA_OK || list == nullptr) return false;
    bool found = false;
    for (int i = 0; i < list->numCameras; ++i) {
        if (strcmp(list->cameraIds[i], npay::ir::kMonoCamera) == 0) found = true;
    }
    ACameraManager_deleteCameraIdList(list);
    return found;
}

void onChange(const char* id, npay::ir::Event event) {
    if (id == nullptr || strcmp(id, npay::ir::kMonoCamera) != 0) return;
    bool present = event == npay::ir::Event::unavailable && monoPresent();
    bool on = npay::ir::wanted(id, event, present);
    std::lock_guard<std::mutex> hold(gLock);
    if (!gLed.changed(on)) return;
    if (!setLed(on)) {
        gLed.forget();
        __android_log_print(ANDROID_LOG_WARN, kTag, "IR LED를 %s지 못했어요", on ? "켜" : "끄");
        return;
    }
    __android_log_print(ANDROID_LOG_INFO, kTag, "IR LED %s", on ? "켬" : "끔");
}

void onAvailable(void*, const char* id) { onChange(id, npay::ir::Event::available); }
void onUnavailable(void*, const char* id) { onChange(id, npay::ir::Event::unavailable); }

ACameraManager_AvailabilityCallbacks gCallbacks{nullptr, onAvailable, onUnavailable};

// 카메라 서버가 보내는 상태 콜백을 받으려면 binder 스레드가 있어야 한다. ABinderProcess_*는 NDK 헤더에 없지만
// 단말의 libbinder_ndk.so가 내보내므로 실행할 때 찾는다. 없으면 카메라 라이브러리가 띄운 스레드에 맡긴다.
void startBinderThreads() {
    void* lib = dlopen("libbinder_ndk.so", RTLD_NOW | RTLD_NOLOAD);
    if (lib == nullptr) lib = dlopen("libbinder_ndk.so", RTLD_NOW);
    using SetMax = bool (*)(uint32_t);
    using Start = void (*)();
    auto setMax = lib ? reinterpret_cast<SetMax>(dlsym(lib, "ABinderProcess_setThreadPoolMaxThreadCount")) : nullptr;
    auto start = lib ? reinterpret_cast<Start>(dlsym(lib, "ABinderProcess_startThreadPool")) : nullptr;
    if (setMax == nullptr || start == nullptr) {
        __android_log_print(ANDROID_LOG_WARN, kTag, "binder 스레드 풀 함수를 찾지 못했어요");
        return;
    }
    setMax(1);
    start();
}

void stop(int) {
    setLed(false);
    _exit(0);
}
} // namespace

int main() {
    struct sigaction action {};
    action.sa_handler = stop;
    sigaction(SIGTERM, &action, nullptr);
    sigaction(SIGINT, &action, nullptr);
    setLed(false);

    startBinderThreads();

    __android_log_print(ANDROID_LOG_INFO, kTag, "시작했어요. 카메라 목록을 기다려요");
    gManager = ACameraManager_create();
    if (gManager == nullptr) {
        __android_log_print(ANDROID_LOG_ERROR, kTag, "카메라 관리자를 만들지 못했어요");
        return 1;
    }
    // cameraserver가 늦게 뜰 수 있으니 목록을 받을 때까지 기다린다. 실패는 처음과 30번마다 남긴다
    for (int tries = 0;; ++tries) {
        ACameraIdList* list = nullptr;
        camera_status_t rc = ACameraManager_getCameraIdList(gManager, &list);
        if (rc == ACAMERA_OK) {
            ACameraManager_deleteCameraIdList(list);
            break;
        }
        if (tries % 30 == 0) {
            __android_log_print(ANDROID_LOG_WARN, kTag, "카메라 목록을 받지 못했어요(%d). 다시 해요", int(rc));
        }
        sleep(1);
    }
    // 등록하면 지금 상태가 바로 한 번 온다(이미 열려 있으면 켠다)
    if (ACameraManager_registerAvailabilityCallback(gManager, &gCallbacks) != ACAMERA_OK) return 1;
    __android_log_print(ANDROID_LOG_INFO, kTag, "카메라 %s번을 지켜보고 있어요", npay::ir::kMonoCamera);
    for (;;) pause();
}

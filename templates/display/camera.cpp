// The camera part of npay-display. The white balance is fixed to daylight, so the picture shows the color of the light instead
// of hiding it. One picture is added up in memory; nothing of it is kept, stored or sent.
#include "camera.hpp"
#include "display.hpp"

#include <android/log.h>
#include <atomic>
#include <camera/NdkCameraDevice.h>
#include <camera/NdkCameraManager.h>
#include <chrono>
#include <condition_variable>
#include <cstring>
#include <dlfcn.h>
#include <media/NdkImageReader.h>
#include <memory>
#include <mutex>
#include <set>
#include <string>

namespace npay::display {
namespace {
#define LOG(...) __android_log_print(ANDROID_LOG_INFO, "npay-display", __VA_ARGS__)
constexpr char kColorCamera[] = "1";  // both cameras look at the user; 0 is the infrared one
constexpr int kFrames = 25;           // the exposure needs about this many to settle

struct Look {
    std::mutex lock;
    std::condition_variable news;
    int frames = 0;
    bool gone = false;
    double ratio = 0;
};

std::mutex busyLock;
std::set<std::string> busy;  // cameras that an app has open

void onAvailable(void*, const char* id) { std::lock_guard hold(busyLock); busy.erase(id); }
void onUnavailable(void*, const char* id) { std::lock_guard hold(busyLock); busy.insert(id); }
bool anyBusy() { std::lock_guard hold(busyLock); return !busy.empty(); }

double judge(AImage* image) {
    int32_t width = 0, height = 0, rowY = 0, rowU = 0, rowV = 0, stepU = 0, stepV = 0;
    int sizeY = 0, sizeU = 0, sizeV = 0;
    uint8_t *y = nullptr, *u = nullptr, *v = nullptr;
    AImage_getWidth(image, &width);
    AImage_getHeight(image, &height);
    if (AImage_getPlaneData(image, 0, &y, &sizeY) || AImage_getPlaneData(image, 1, &u, &sizeU) || AImage_getPlaneData(image, 2, &v, &sizeV) ||
        AImage_getPlaneRowStride(image, 0, &rowY) || AImage_getPlaneRowStride(image, 1, &rowU) || AImage_getPlaneRowStride(image, 2, &rowV) ||
        AImage_getPlanePixelStride(image, 1, &stepU) || AImage_getPlanePixelStride(image, 2, &stepV)) return 0;
    Scene scene;
    for (int row = 0; row < height; row += 4) {
        for (int col = 0; col < width; col += 4) {
            const int atY = row * rowY + col, atU = row / 2 * rowU + col / 2 * stepU, atV = row / 2 * rowV + col / 2 * stepV;
            if (atY < sizeY && atU < sizeU && atV < sizeV) scene.add(y[atY], u[atU], v[atV]);
        }
    }
    return scene.redOverBlue();
}

void onImage(void* context, AImageReader* reader) {
    Look& look = *static_cast<Look*>(context);
    AImage* image = nullptr;
    if (AImageReader_acquireLatestImage(reader, &image) != AMEDIA_OK) return;
    std::lock_guard hold(look.lock);
    if (++look.frames == kFrames) look.ratio = judge(image);
    if (look.frames >= kFrames) look.news.notify_all();
    AImage_delete(image);
}

void leave(void* context) {
    Look& look = *static_cast<Look*>(context);
    std::lock_guard hold(look.lock);
    look.gone = true;
    look.news.notify_all();
}

// The smallest picture with at least 300 rows.
bool pictureSize(const ACameraMetadata* info, int32_t& width, int32_t& height) {
    ACameraMetadata_const_entry sizes{};
    if (ACameraMetadata_getConstEntry(info, ACAMERA_SCALER_AVAILABLE_STREAM_CONFIGURATIONS, &sizes) != ACAMERA_OK) return false;
    for (uint32_t i = 0; i + 3 < sizes.count; i += 4) {
        const int32_t* s = sizes.data.i32 + i;
        if (s[0] != AIMAGE_FORMAT_YUV_420_888 || s[3] != ACAMERA_SCALER_AVAILABLE_STREAM_CONFIGURATIONS_OUTPUT || s[2] < 300) continue;
        if (width == 0 || s[1] * s[2] < width * height) width = s[1], height = s[2];
    }
    return width != 0;
}

bool hasDaylight(const ACameraMetadata* info) {
    ACameraMetadata_const_entry modes{};
    if (ACameraMetadata_getConstEntry(info, ACAMERA_CONTROL_AWB_AVAILABLE_MODES, &modes) != ACAMERA_OK) return false;
    for (uint32_t i = 0; i < modes.count; ++i) if (modes.data.u8[i] == ACAMERA_CONTROL_AWB_MODE_DAYLIGHT) return true;
    return false;
}

template <typename T, typename F> std::unique_ptr<T, F> hold(T* thing, F end) { return {thing, end}; }
}  // namespace

// The NDK has no header for these functions, but every system has them (as in npay-ir).
void startCallbacks() {
    void* lib = dlopen("libbinder_ndk.so", RTLD_NOW);
    const auto most = lib ? reinterpret_cast<bool (*)(uint32_t)>(dlsym(lib, "ABinderProcess_setThreadPoolMaxThreadCount")) : nullptr;
    const auto start = lib ? reinterpret_cast<void (*)()>(dlsym(lib, "ABinderProcess_startThreadPool")) : nullptr;
    if (!most || !start) return;
    most(2);
    start();
}

double lookAtRoom() {
    // Lives as long as the process: it tells which cameras are in use.
    static ACameraManager* manager = [] {
        ACameraManager* m = ACameraManager_create();
        static ACameraManager_AvailabilityCallbacks calls{nullptr, onAvailable, onUnavailable};
        if (m) ACameraManager_registerAvailabilityCallback(m, &calls);
        return m;
    }();
    if (!manager) return 0;
    ACameraMetadata* info = nullptr;
    if (const int bad = ACameraManager_getCameraCharacteristics(manager, kColorCamera, &info)) {
        LOG("no color camera (%d)", bad);
        return 0;
    }
    const auto facts = hold(info, ACameraMetadata_free);
    int32_t width = 0, height = 0;
    if (!pictureSize(info, width, height) || !hasDaylight(info)) {
        LOG("the camera has no daylight mode or no fitting picture");
        return 0;
    }
    if (anyBusy()) return 0;

    // The callbacks may still run while the camera closes, so everything they use goes away after it.
    auto look = std::make_unique<Look>();
    AImageReader* made = nullptr;
    if (const int bad = AImageReader_new(width, height, AIMAGE_FORMAT_YUV_420_888, 3, &made)) {
        LOG("no pictures (%d)", bad);
        return 0;
    }
    const auto reader = hold(made, AImageReader_delete);
    AImageReader_ImageListener listener{look.get(), onImage};
    ANativeWindow* window = nullptr;
    if (AImageReader_setImageListener(made, &listener) || AImageReader_getWindow(made, &window)) return 0;

    ACameraDevice_StateCallbacks states{look.get(), [](void* c, ACameraDevice*) { leave(c); }, [](void* c, ACameraDevice*, int) { leave(c); }};
    ACameraDevice* opened = nullptr;
    if (const int bad = ACameraManager_openCamera(manager, kColorCamera, &states, &opened)) {
        LOG("the camera does not open (%d)", bad);
        return 0;
    }
    const auto device = hold(opened, ACameraDevice_close);

    ACaptureSessionOutputContainer* outputs = nullptr;
    ACaptureSessionOutput* output = nullptr;
    ACameraOutputTarget* target = nullptr;
    ACaptureRequest* request = nullptr;
    ACameraCaptureSession* session = nullptr;
    ACameraCaptureSession_stateCallbacks quiet{nullptr, [](void*, ACameraCaptureSession*) {}, [](void*, ACameraCaptureSession*) {},
                                               [](void*, ACameraCaptureSession*) {}};
    const uint8_t daylight = ACAMERA_CONTROL_AWB_MODE_DAYLIGHT;
    const bool runs = !ACaptureSessionOutputContainer_create(&outputs) && !ACaptureSessionOutput_create(window, &output) &&
                      !ACaptureSessionOutputContainer_add(outputs, output) && !ACameraOutputTarget_create(window, &target) &&
                      !ACameraDevice_createCaptureRequest(opened, TEMPLATE_PREVIEW, &request) && !ACaptureRequest_addTarget(request, target) &&
                      !ACaptureRequest_setEntry_u8(request, ACAMERA_CONTROL_AWB_MODE, 1, &daylight) &&
                      !ACameraDevice_createCaptureSession(opened, outputs, &quiet, &session) &&
                      !ACameraCaptureSession_setRepeatingRequest(session, nullptr, 1, &request, nullptr);
    double ratio = 0;
    if (runs) {
        std::unique_lock wait(look->lock);
        look->news.wait_for(wait, std::chrono::seconds(4), [&] { return look->gone || look->frames >= kFrames; });
        ratio = look->ratio;
        if (!look->gone && look->frames < kFrames) LOG("only %d pictures came", look->frames);
    } else {
        LOG("the camera does not start");
    }
    if (session) {
        ACameraCaptureSession_stopRepeating(session);
        ACameraCaptureSession_close(session);
    }
    if (request) ACaptureRequest_free(request);
    if (target) ACameraOutputTarget_free(target);
    if (output) ACaptureSessionOutput_free(output);
    if (outputs) ACaptureSessionOutputContainer_free(outputs);
    return ratio;
}
}  // namespace npay::display

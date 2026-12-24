// IR LED를 켤지 정하는 규칙. NDK·sysfs와 떼어 두어 호스트에서 시험한다(tests/ir_test.cpp).
#pragma once

#include <cstring>

namespace npay::ir {
// 흑백(IR) 카메라 id. 이 단말은 1번이 컬러, 0번이 흑백이다(둘 다 앞쪽이지만 HAL은 0번을 BACK으로 등록한다).
inline constexpr const char* kMonoCamera = "0";

enum class Event { available, unavailable };

// 0번 카메라 소식 하나로 LED를 켤지 정한다. id가 다르면 false(그 카메라는 상관없다).
// unavailable은 누가 카메라를 실제로 열었을 때 온다. 목록을 읽거나 열기에 실패하면 오지 않는다.
// 다만 cameraserver가 죽으면 NDK가 모든 카메라를 unavailable로 알리므로, 그때는 목록에서 빠진 것(present=false)으로 가른다.
inline bool wanted(const char* id, Event event, bool present) {
    return id != nullptr && std::strcmp(id, kMonoCamera) == 0 && event == Event::unavailable && present;
}

// 마지막으로 쓴 값을 기억해 같은 값은 다시 쓰지 않는다. 쓰기에 실패하면 forget()으로 다음에 다시 쓰게 한다.
class Led {
public:
    bool changed(bool on) {
        int value = on ? 1 : 0;
        if (value == last_) return false;
        last_ = value;
        return true;
    }
    void forget() { last_ = -1; }

private:
    int last_ = -1;
};
} // namespace npay::ir

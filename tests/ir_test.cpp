// 호스트에서 도는 IR LED 규칙 시험. tests/test_build_rom.py가 c++로 컴파일해서 실행한다.
#undef NDEBUG
#include "../templates/ir/ir.hpp"

#include <cassert>

using npay::ir::Event;
using npay::ir::Led;
using npay::ir::wanted;

int main() {
    // 흑백(0번)이 실제로 열리면 켜고, 닫히면 끈다
    assert(wanted("0", Event::unavailable, true));
    assert(!wanted("0", Event::available, true));
    assert(!wanted("0", Event::available, false));
    // 컬러(1번)나 다른 카메라는 상관없다
    assert(!wanted("1", Event::unavailable, true));
    assert(!wanted("10", Event::unavailable, true));
    assert(!wanted(nullptr, Event::unavailable, true));
    // cameraserver가 죽어 목록에서 빠진 '쓸 수 없음'은 열린 게 아니다
    assert(!wanted("0", Event::unavailable, false));

    Led led;
    assert(led.changed(false)); // 처음에는 꺼짐도 쓴다
    assert(!led.changed(false));
    assert(led.changed(true));
    assert(!led.changed(true));
    led.forget(); // 쓰기에 실패하면 같은 값도 다시 쓴다
    assert(led.changed(true));
    return 0;
}

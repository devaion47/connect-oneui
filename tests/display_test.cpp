// templates/display/display.hpp의 호스트 테스트.
#include "../templates/display/display.hpp"

#include <algorithm>
#include <cstdio>
#include <cstdlib>

using namespace npay::display;
#define CHECK(x) do { if (!(x)) { std::printf("%d: %s\n", __LINE__, #x); std::exit(1); } } while (0)

int main() {
    CHECK((gains(kNeutral) == std::array<int, 3>{1024, 1024, 1024}));  // 가운데는 아무것도 바꾸지 않는다
    for (int w = 0; w <= kWarmest; ++w) {
        const auto g = gains(w);
        CHECK(*std::max_element(g.begin(), g.end()) == 1024 && *std::min_element(g.begin(), g.end()) > 600);
        CHECK(w >= 50 ? g[0] >= g[1] && g[1] >= g[2] : g[0] <= g[1] && g[1] <= g[2]);
        if (w > 0) CHECK(gains(w - 1)[0] <= g[0] && gains(w - 1)[2] >= g[2]);  // 따뜻할수록 빨강은 늘고 파랑은 준다
    }

    Settings day, warm;
    warm.warmth = 60;
    CHECK(valid(day) && valid(warm) && !isNight(day, 1300));
    for (int i = 0; i < int(sizeof(Settings)); ++i) {  // 어느 자리든 255면 틀린 설정이다. 분의 아랫자리(4, 6번째)만 예외다
        Settings bad;
        reinterpret_cast<Byte*>(&bad)[i] = 255;
        CHECK(valid(bad) == (i == 4 || i == 6));
    }

    Choice c(warm);
    const auto with = [](Settings s, int warmth) { s.warmth = Byte(warmth); return s; };
    CHECK(c.warmth(720, 0) == 60 && !c.trying() && !c.expire(1) && c.mayKeep(warm) && !c.mayKeep(with(warm, 61)) && c.mayKeep(day));
    c.tryOut(with(warm, 80), 1000);
    CHECK(c.warmth(720, 0) == 80 && c.left(1000) == kTrialMs && !c.expire(10'999) && c.mayKeep(with(warm, 80)) && !c.mayKeep(with(warm, 81)));
    c.tryOut(with(warm, 90), 5000);  // 다시 고르면 처음부터 센다
    CHECK(!c.expire(14'999) && c.expire(15'000) && c.warmth(720, 0) == 60 && !c.trying() && !c.mayKeep(with(warm, 90)));  // 답이 없으면 전에 정한 색
    c.tryOut(with(warm, 80), 0);
    c.undo();
    CHECK(c.warmth(720, 0) == 60 && c.left(0) == 0);

    // 밤. 21시부터 7시까지
    Settings night = warm;
    night.night = 1;
    CHECK(c.mayKeep(night));  // 색이 아닌 것은 묻지 않는다
    c.keep(night);
    CHECK(c.warmth(1259, 0) == 60 && c.warmth(1260, 0) == 75 && c.warmth(0, 0) == 75 && c.warmth(419, 0) == 75 && c.warmth(420, 0) == 60);
    night.nightWarmth = 90;
    c.tryOut(night, 0);
    CHECK(c.warmth(720, 0) == 90);  // 낮에 밤 색을 고르면 그 색을 보여 준다
    c.tryOut(night, 1);
    CHECK(c.warmth(720, 0) == 90);
    c.tryOut(with(night, 55), 2);
    CHECK(c.warmth(0, 0) == 55);  // 밤에 낮 색을 고를 때도
    c.keep(with(night, 55));
    CHECK(c.warmth(0, 0) == 90 && c.warmth(720, 0) == 55);
    night.until = night.from;
    CHECK(!isNight(night, 1260));

    // 주변 빛
    CHECK(c.warmth(720, 30) == 55);  // 꺼져 있으면 보지 않는다
    night.ambient = 1;
    c.keep(night);
    CHECK(c.warmth(720, 30) == 90 && c.warmth(720, -8) == 52);
    night.nightWarmth = 100;
    night.until = {0, 0};
    c.tryOut(night, 0);
    CHECK(c.warmth(1300, 30) == 100);  // 끝을 넘지 않는다
    CHECK(shift(1) == 0 && shift(.5) == -8 && shift(0) == -8 && shift(100) == 30);
    for (double r = .1; r < 9; r += .1) CHECK(shift(r) <= shift(r + .1) && shift(r) >= -8 && shift(r) <= 30);

    Scene empty, dark, gray, lamp, sky, things;
    for (int i = 0; i < 100; ++i) {
        dark.add(20, 128, 128);
        gray.add(120, 128, 128);
        lamp.add(120, 98, 148);
        sky.add(120, 143, 118);
        things.add(120, i < 80 ? 40 : 128, 128);  // 진한 색은 물건의 색이다
    }
    CHECK(empty.redOverBlue() == 0 && dark.redOverBlue() == 0 && shift(gray.redOverBlue()) == 0 && shift(things.redOverBlue()) == 0);
    CHECK(shift(lamp.redOverBlue()) > 5 && shift(sky.redOverBlue()) < 0);
}

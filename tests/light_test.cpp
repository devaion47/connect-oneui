// Host test of the settings, the conditions and the effects of the lighting. tests/test_light.py compiles and runs it.
#undef NDEBUG
#include "../templates/light/light.hpp"

#include <cassert>
#include <cstring>
#include <vector>

using namespace npay::light;

static Byte* bytes(Settings& s) { return reinterpret_cast<Byte*>(&s); }
static bool near(double a, double b, double by = 1e-6) { return std::abs(a - b) <= by; }

static Settings make(Effect effect, Byte speed = 100, bool together = false) {
    Settings s;
    s.on = 1;
    s.effect = Byte(effect);
    s.speed = speed;
    s.level = 100;
    s.zones = together ? 7 : 3;
    s.color = {{{255, 255, 255}, {255, 255, 255}}};
    return s;
}

static void settings() {
    // The layout that the app and the file use.
    Settings s;
    const Byte first[]{0, 0, 50, 60, 7, 0};
    const Byte night[]{0, 1380 >> 8, 1380 & 255, 420 >> 8, 420 & 255};
    assert(memcmp(bytes(s), first, sizeof(first)) == 0 && memcmp(bytes(s) + 12, night, sizeof(night)) == 0);
    assert(memcmp(bytes(s) + 6, bytes(s) + 9, 3) == 0);  // zones is 7: both slots have the same color
    assert(valid(s));

    const struct { int at; Byte most; } limits[]{{0, 1}, {1, 7}, {2, 100}, {3, 100}, {4, 7}, {5, 2}, {12, 1}};
    for (auto [at, most] : limits) {
        Settings t;
        bytes(t)[at] = most;
        assert(valid(t));
        for (int over : {most + 1, 255}) {
            bytes(t)[at] = Byte(over);
            assert(!valid(t));
        }
    }
    for (int zones = 0; zones < 8; ++zones) {
        Settings t;
        t.zones = Byte(zones);
        assert(valid(t) == (zones != 0 && zones != 4));
    }
    Settings t;
    t.level = 1;
    assert(valid(t));
    t.level = 0;
    assert(!valid(t));
    for (int at : {13, 15}) {
        Settings u;
        bytes(u)[at] = 1439 >> 8, bytes(u)[at + 1] = 1439 & 255;
        assert(valid(u));
        ++bytes(u)[at + 1];
        assert(!valid(u));
    }
}

static void conditions() {
    Settings s;
    assert(allowed(s, true, 0) && allowed(s, false, 0));
    s.when = 1;
    assert(allowed(s, true, 0) && !allowed(s, false, 0));
    s.when = 2;
    assert(!allowed(s, true, 0) && allowed(s, false, 0));

    // 23:00 to 07:00, over midnight. Off from the first minute, on again from the last.
    s = Settings{};
    assert(allowed(s, true, 1400));  // not switched on
    s.quiet = 1;
    for (int minute = 0; minute < 1440; ++minute) assert(allowed(s, true, minute) == (minute >= 420 && minute < 1380));
    std::swap(s.from, s.until);  // 07:00 to 23:00, within one day
    for (int minute = 0; minute < 1440; ++minute) assert(allowed(s, true, minute) == (minute < 420 || minute >= 1380));
    s.from = s.until;  // the same time: no condition
    for (int minute = 0; minute < 1440; ++minute) assert(allowed(s, true, minute));
    s.from = {0, 0}, s.until = {1439 >> 8, 1439 & 255};
    for (int minute = 0; minute < 1440; ++minute) assert(allowed(s, true, minute) == (minute == 1439));
    s.when = 1;  // both have to allow it
    assert(allowed(s, true, 1439) && !allowed(s, false, 1439));
}

static void values() {
    assert(led(0, 255) == 0 && led(1, 255) == 255 && led(1, 100) == 100);
    assert(led(.5, 255) == 55 && led(.5, 1000) == 218);  // max * 0.5^2.2
    assert(led(1e-9, 255) == 1);                         // a color never disappears
    for (int i = 0, last = 0; i <= 1000; ++i) {
        int value = led(i / 1000., 255);
        assert(value >= last && value <= 255);
        last = value;
    }
    assert(seen(0, 255) == 0 && seen(255, 255) == 1);
    for (int i = 1; i <= 255; ++i) assert(led(seen(i, 255), 255) == i);  // a color of another program, back for the screen
}

static void periods() {
    const struct { Effect effect; double slow, fast; } ends[]{{Effect::breathe, 8, 1.6}, {Effect::blink, 4, .6},
        {Effect::heartbeat, 3, .9}, {Effect::rainbow, 30, 3}, {Effect::alternate, 6, 1}, {Effect::blend, 12, 2}};
    for (auto [effect, slow, fast] : ends) {
        assert(near(period(make(effect, 0)), slow) && near(period(make(effect, 100)), fast));
        assert(near(period(make(effect, 50)), std::sqrt(slow * fast)));
        for (Byte speed = 0; speed < 100; ++speed) assert(period(make(effect, speed)) > period(make(effect, speed + 1)));
    }
    assert(period(make(Effect::candle, 0)) > period(make(Effect::candle, 100)));
}

// Every effect, at every kind of setting: in range, no jump from one millisecond to the next (also where a round ends and
// after months), and dark where the settings say so.
static void frames() {
    for (int effect = 0; effect < 8; ++effect) for (Byte speed : {0, 50, 100}) for (bool together : {false, true}) {
        Settings s = make(Effect(effect), speed, together);
        s.color = {{{255, 128, 0}, {0, 64, 255}}};
        const double step = .001 / period(s);
        for (double start : {0., 200 * 86400 / period(s)}) for (int zone : {0, 1}) {
            Rgb last = shade(s, zone, start);
            for (int i = 1; i * step < 5; ++i) {
                Rgb now = shade(s, zone, start + i * step);
                for (int c = 0; c < 3; ++c) {
                    assert(now[c] >= 0 && now[c] <= 1 + 1e-9);
                    assert(near(now[c], last[c], .02));
                }
                last = now;
            }
        }
        for (double turns : {0., .3, 7.7}) {
            Rgb full = shade(s, 0, turns);
            Settings t = s;
            t.level = 25;
            Rgb quarter = shade(t, 0, turns);
            for (int c = 0; c < 3; ++c) assert(near(quarter[c], full[c] / 4));
            t = s;
            t.zones = together ? 6 : 2;
            assert(shade(t, 0, turns) == Rgb{} && shade(t, 1, turns) == shade(s, 1, turns));
            t.zones = together ? 5 : 1;
            assert(shade(t, 1, turns) == Rgb{} && shade(t, 0, turns) == full);
        }
        // The same picture round after round, however long it has been on.
        if (Effect(effect) != Effect::candle) for (int zone : {0, 1}) for (double turns = 0; turns < 1; turns += .01) {
            Rgb a = shade(s, zone, turns), b = shade(s, zone, turns + 3e7);
            for (int c = 0; c < 3; ++c) assert(near(a[c], b[c], 1e-5));
        }
        // Black stays black, except where the effect brings its own color.
        s.color = {};
        if (Effect(effect) == Effect::rainbow || (Effect(effect) == Effect::blend && together)) continue;
        for (double turns = 0; turns < 3; turns += .01) assert(shade(s, 0, turns) == Rgb{} && shade(s, 1, turns) == Rgb{});
    }
}

// Not more than three flashes in any second, the limit for people with photosensitive epilepsy (WCAG 2.3.1). A flash is up
// and down again by a tenth of the full light, here in any of the three colors. The fastest speed is the worst case.
static void flashes() {
    for (int effect = 0; effect < 8; ++effect) for (bool together : {false, true}) for (int zone : {0, 1})
    for (int c = 0; c < 3; ++c) {
        Settings s = make(Effect(effect), 100, together);
        s.color[1 - zone] = {};  // black in the other slot: the largest change that blend can make
        const double step = .001 / period(s);
        std::vector<int> turned;  // the milliseconds at which the light had gone up, down, up... that far
        double low = 1, high = 0;
        for (int ms = 0; ms < 30000; ++ms) {
            const double light = std::pow(shade(s, zone, ms * step)[c], 2.2);
            low = std::min(low, light), high = std::max(high, light);
            if (turned.size() % 2 ? light > high - .1 : light < low + .1) continue;
            turned.push_back(ms), low = high = light;
        }
        for (size_t i = 6; i < turned.size(); ++i) assert(turned[i] - turned[i - 6] >= 1000);
        if (Effect(effect) == Effect::blink) assert(turned.size() == 100);  // it does find them: 30 s, a round takes 0.6 s
    }
}

static double share(const Settings& s, int zone, double from, double to) {  // of a round, how much is between two values
    int count = 0;
    for (int i = 0; i < 10000; ++i) {
        double value = shade(s, zone, i / 10000.)[0];
        count += value >= from && value <= to;
    }
    return count / 10000.;
}

static void looks() {
    Settings s = make(Effect::steady);
    s.color = {{{255, 128, 0}, {0, 64, 255}}};
    s.level = 50;
    for (double turns : {0., .4, 9.9}) {
        Rgb msr = shade(s, 0, turns), ic = shade(s, 1, turns);
        assert(near(msr[0], .5) && near(msr[1], 64 / 255.) && msr[2] == 0);
        assert(ic[0] == 0 && near(ic[1], 32 / 255.) && near(ic[2], .5));
    }

    // breathe: from 4% up to everything and back. Apart, IC is half a round behind.
    s = make(Effect::breathe, 100, true);
    assert(near(shade(s, 0, 0)[0], .04) && near(shade(s, 0, .5)[0], 1) && near(shade(s, 0, .25)[0], .52));
    assert(near(shade(s, 1, .1)[0], shade(s, 0, .1)[0]));
    s.zones = 3;
    for (double turns = 1; turns < 2; turns += .01) assert(near(shade(s, 1, turns)[0], shade(s, 0, turns - .5)[0]));

    // blink: half on, half off, with edges of 60 ms. It starts by coming on.
    for (Byte speed : {0, 100}) {
        s = make(Effect::blink, speed);
        const double edge = .06 / period(s);
        assert(near(shade(s, 0, 0)[0], 0) && near(shade(s, 0, edge / 2)[0], .5) && near(shade(s, 0, edge)[0], 1));
        assert(near(shade(s, 0, .5)[0], 1) && near(shade(s, 0, .5 + edge)[0], 0) && near(shade(s, 0, .999)[0], 0));
        assert(near(share(s, 0, .5, 1), .5, 1e-3));
    }

    // heartbeat: two short beats, then rest at 4% for more than half of the round.
    s = make(Effect::heartbeat);
    int beats = 0;
    for (double turns = 0; turns < 1; turns += .001) {
        double a = shade(s, 0, turns)[0], b = shade(s, 0, turns + .001)[0], c = shade(s, 0, turns + .002)[0];
        assert(a >= .04 - 1e-9);
        if (b > a && b >= c) ++beats, assert(b > .99 && turns < .4);
    }
    assert(beats == 2 && share(s, 0, .0399, .0401) > .5);

    // candle: between 45% and 100%, never the same, and not the same in both slots.
    s = make(Effect::candle);
    double low = 1, high = 0, apart = 0, again = 0;
    for (double turns = 0; turns < 2000; turns += .1) {
        double msr = shade(s, 0, turns)[0], ic = shade(s, 1, turns)[0];
        low = std::min(low, msr), high = std::max(high, msr);
        apart = std::max(apart, std::abs(msr - ic)), again = std::max(again, std::abs(msr - shade(s, 0, turns + 1000)[0]));
    }
    assert(low >= .45 && low < .5 && high <= 1 && high > .95 && apart > .3 && again > .3);

    // rainbow: red, green, blue, whatever the chosen color. Apart, IC is a third of a round ahead.
    s = make(Effect::rainbow, 100, true);
    s.color = {};
    const Rgb wheel[]{{1, 0, 0}, {1, 1, 0}, {0, 1, 0}, {0, 1, 1}, {0, 0, 1}, {1, 0, 1}};
    for (int i = 0; i < 6; ++i) for (int zone : {0, 1}) for (int c = 0; c < 3; ++c)
        assert(near(shade(s, zone, i / 6.)[c], wheel[i][c]));
    s.zones = 3;
    for (double turns = 0; turns < 1; turns += .01) for (int c = 0; c < 3; ++c)
        assert(near(shade(s, 1, turns)[c], shade(s, 0, turns + 1 / 3.)[c]));

    // alternate: MSR, then IC, and both while one passes to the other.
    s = make(Effect::alternate);
    assert(near(shade(s, 0, 0)[0], 1) && shade(s, 1, 0)[0] == 0 && shade(s, 0, .5)[0] == 0 && near(shade(s, 1, .5)[0], 1));
    for (double turns = 0; turns < 1; turns += .01) assert(near(shade(s, 0, turns)[0] + shade(s, 1, turns)[0], 1));
    assert(share(s, 0, .1, .9) > .1);

    // blend: apart, the slots change colors with each other. Together, both go from the color to its opposite.
    s = make(Effect::blend);
    s.color = {{{255, 128, 0}, {0, 64, 255}}};
    for (int c = 0; c < 3; ++c) {
        assert(near(shade(s, 0, 0)[c], s.color[0][c] / 255.) && near(shade(s, 1, 0)[c], s.color[1][c] / 255.));
        assert(near(shade(s, 0, .5)[c], s.color[1][c] / 255.) && near(shade(s, 1, .5)[c], s.color[0][c] / 255.));
        assert(near(shade(s, 0, .25)[c], shade(s, 1, .25)[c]));
    }
    s = make(Effect::blend, 100, true);
    s.color = {{{255, 128, 0}, {255, 128, 0}}};
    for (int zone : {0, 1}) {
        Rgb own = shade(s, zone, 0), other = shade(s, zone, .5);
        assert(near(own[0], 1) && near(own[1], 128 / 255.) && own[2] == 0);
        assert(near(other[0], 0) && near(other[1], 127 / 255.) && near(other[2], 1));
    }
}

int main() {
    settings();
    conditions();
    values();
    periods();
    frames();
    flashes();
    looks();
}

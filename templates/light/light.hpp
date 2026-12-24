// What the lighting shows: the settings, when they let the light on, and the effects. No files and no clock here, so
// tests/light_test.cpp checks all of it on the host.
#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstdint>

namespace npay::light {
using Byte = uint8_t;
using Rgb = std::array<double, 3>;  // 0 to 1, as a screen shows it: before the gamma of the LEDs
enum class Effect : Byte { steady, breathe, blink, heartbeat, candle, rainbow, alternate, blend };

// The settings, in the file and in the messages exactly as they are here.
struct Settings {
    Byte on = 0;
    Byte effect = 0;
    Byte speed = 50;  // 0 slow, 100 fast
    Byte level = 60;  // brightness in percent
    Byte zones = 7;   // 1 MSR, 2 IC, 4 both in the same color
    Byte when = 0;    // 0 always, 1 while the screen is on, 2 while it is off
    std::array<std::array<Byte, 3>, 2> color{{{255, 180, 107}, {255, 180, 107}}};  // MSR, IC: a warm white
    Byte quiet = 0;   // off at night: from and until are minutes of the day, high byte first
    std::array<Byte, 2> from{1380 >> 8, 1380 & 255}, until{420 >> 8, 420 & 255};
};
static_assert(sizeof(Settings) == 17);

inline int minutes(const std::array<Byte, 2>& time) { return time[0] << 8 | time[1]; }

inline bool valid(const Settings& s) {
    return s.on <= 1 && s.effect <= Byte(Effect::blend) && s.speed <= 100 && s.level >= 1 && s.level <= 100 &&
           s.zones <= 7 && (s.zones & 3) && s.when <= 2 && s.quiet <= 1 && minutes(s.from) < 1440 && minutes(s.until) < 1440;
}

// Whether the light may be on now. A night that ends at the minute it starts is no night.
inline bool allowed(const Settings& s, bool screen, int minute) {
    const int from = minutes(s.from), until = minutes(s.until);
    const bool night = from <= until ? minute >= from && minute < until : minute >= from || minute < until;
    return !(s.quiet && night) && (s.when == 0 || screen == (s.when == 1));
}

// Seconds for one round of the effect. For candle it is the time from one height of the flame to the next.
inline double period(const Settings& s) {
    constexpr double ends[][2]{{1, 1}, {8, 1.6}, {4, .6}, {3, .9}, {.6, .2}, {30, 3}, {6, 1}, {12, 2}};
    const auto [slow, fast] = ends[s.effect];
    return slow * std::pow(fast / slow, s.speed / 100.);
}

// 0 at the start of a round, 1 in the middle, 0 at the end, and smooth all the way.
inline double wave(double turns) { return (1 - std::cos(2 * 3.141592653589793 * turns)) / 2; }

// The height of the flame at one step, 0 to 1: always the same for the same step, but without a pattern (SplitMix64).
inline double flame(uint64_t step) {
    step = (step + 1) * 0x9e3779b97f4a7c15;
    step = (step ^ step >> 30) * 0xbf58476d1ce4e5b9;
    step = (step ^ step >> 27) * 0x94d049bb133111eb;
    return double((step ^ step >> 31) >> 32) / UINT32_MAX;
}

// What one slot (0 MSR, 1 IC) shows after that many rounds of the effect.
inline Rgb shade(const Settings& s, int zone, double turns) {
    if (!(s.zones >> zone & 1)) return {};
    const bool apart = !(s.zones & 4);
    const double x = turns - std::floor(turns);  // how far into this round
    Rgb rgb;
    for (int i = 0; i < 3; ++i) rgb[i] = s.color[zone][i] / 255.;
    double light = 1;
    switch (Effect(s.effect)) {
    case Effect::steady:
        break;
    case Effect::breathe:
        light = .04 + .96 * wave(x - (apart && zone ? .5 : 0));
        break;
    case Effect::blink: {
        const double edge = .06 / period(s);  // 60 ms
        light = std::clamp(x / edge, 0., 1.) - std::clamp((x - .5) / edge, 0., 1.);
        break;
    }
    case Effect::heartbeat:
        light = .04;
        for (double beat : {0., .22}) if (x > beat && x < beat + .18) light += .96 * wave((x - beat) / .18);
        break;
    case Effect::candle: {
        const uint64_t step = uint64_t(turns) * 2 + zone;  // even steps for MSR, odd ones for IC
        const double dip = flame(step) + (flame(step + 2) - flame(step)) * wave(x / 2);
        light = 1 - .55 * dip * dip;  // squared: mostly bright, sometimes low
        break;
    }
    case Effect::rainbow:
        for (int i = 0; i < 3; ++i) {
            const double hue = x + (apart && zone ? 1 / 3. : 0) - i / 3.;
            rgb[i] = std::clamp(std::abs(6 * (hue - std::floor(hue)) - 3) - 1, 0., 1.);
        }
        break;
    case Effect::alternate:
        light = std::clamp(1.5 - 2 * wave(x - .5 * zone), 0., 1.);
        break;
    case Effect::blend:
        for (int i = 0; i < 3; ++i) {
            const double other = apart ? s.color[1 - zone][i] / 255. : 1 - rgb[i];
            rgb[i] += (other - rgb[i]) * wave(x);
        }
        break;
    }
    for (double& c : rgb) c *= light * s.level / 100;
    return rgb;
}

// The value for the LED driver, whose current is linear. A color that is not black stays visible.
inline int led(double c, int max) { return c > 0 ? std::max(1, int(std::lround(max * std::pow(c, 2.2)))) : 0; }

// The other way around: how a value that another program wrote looks on a screen.
inline double seen(int value, int max) { return std::pow(double(value) / max, 1 / 2.2); }
} // namespace npay::light

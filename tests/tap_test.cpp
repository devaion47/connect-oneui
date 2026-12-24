// Host test of the search for a double tap. tests/test_tap.py compiles and runs it.
#undef NDEBUG
#include "../templates/tap/tap.hpp"

#include <cassert>

using namespace npay::tap;

struct Panel {
    DoubleTap taps;
    int64_t time = 1000;
    int id = 0;

    bool sync(int64_t after = 0) { return taps.feed(kSyn, kReport, 0, time += after); }
    void put(int slot, int x, int y) {
        taps.feed(kAbs, kSlot, slot, time);
        taps.feed(kAbs, kId, id++, time);
        taps.feed(kAbs, kX, x, time);
        taps.feed(kAbs, kY, y, time);
    }
    void lift(int slot) {
        taps.feed(kAbs, kSlot, slot, time);
        taps.feed(kAbs, kId, -1, time);
    }
    bool tap(int x, int y, int64_t gap = 150, int64_t hold = 60) {
        time += gap;
        put(0, x, y);
        assert(!sync());
        time += hold;
        lift(0);
        return sync();
    }
};

int main() {
    { Panel p; assert(!p.tap(400, 600)); assert(p.tap(430, 570)); assert(!p.tap(400, 600)); assert(p.tap(400, 600)); }
    { Panel p; assert(!p.tap(400, 600)); assert(!p.tap(400, 600, kGapMax + 1)); assert(p.tap(400, 600)); }  // the late one is a new first
    { Panel p; assert(!p.tap(400, 600)); assert(!p.tap(400, 600, kGapMin - 1)); }
    { Panel p; assert(!p.tap(400, 600)); assert(!p.tap(400 + kNear + 1, 600)); }
    { Panel p; assert(!p.tap(400, 600)); assert(!p.tap(400, 600, 150, kLongest + 1)); assert(!p.tap(400, 600)); }  // a rest in between
    {   // a wipe
        Panel p;
        assert(!p.tap(400, 600));
        p.time += 100; p.put(0, 400, 600); assert(!p.sync());
        p.taps.feed(kAbs, kX, 400 + kMove + 1, p.time); assert(!p.sync(20));
        p.taps.feed(kAbs, kX, 400, p.time); assert(!p.sync(20));
        p.lift(0); assert(!p.sync(20)); assert(!p.tap(400, 600));
    }
    {   // two fingers
        Panel p;
        assert(!p.tap(400, 600));
        p.time += 100; p.put(0, 400, 600); p.put(1, 100, 100); assert(!p.sync());
        p.lift(1); assert(!p.sync(20)); p.lift(0); assert(!p.sync(20)); assert(!p.tap(400, 600));
    }
    {   // the kernel does not repeat a position that stayed the same
        Panel p;
        std::array<Finger, 10> state{};
        state[0] = {-1, 400, 600};
        p.taps.start(state, 0);
        for (int i = 0; i < 2; ++i) {
            p.time += 150; p.taps.feed(kAbs, kId, i, p.time); assert(!p.sync());
            p.taps.feed(kAbs, kId, -1, p.time); assert(p.sync(50) == (i == 1));
        }
    }
    {   // a finger that was there before
        Panel p;
        std::array<Finger, 10> state{};
        state[0] = {7, 400, 600};
        p.taps.start(state, 0);
        p.lift(0); assert(!p.sync(50)); assert(!p.tap(400, 600)); assert(p.tap(400, 600));
    }
    { Panel p; p.put(99, 1, 1); assert(!p.sync()); assert(!p.tap(400, 600)); assert(p.tap(400, 600)); }  // a slot that does not exist
}

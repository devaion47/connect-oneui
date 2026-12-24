#pragma once
#include "protocol.hpp"

namespace npay {
enum class Op : Byte { identity = 1, rf, ic, msr, ledMsr, ledIc, recover };
Summary inspect(Op op);
void led(Op op, const Summary& rgb);
}

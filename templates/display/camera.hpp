// Looks at the room through the color camera for about a second and says how much more red than blue its light has.
#pragma once

namespace npay::display {
// 0 when it is too dark, or when the camera cannot be used now, for example because an app has one open. Takes up to 6 seconds.
double lookAtRoom();
void startCallbacks();  // once per process, before the first look
}  // namespace npay::display

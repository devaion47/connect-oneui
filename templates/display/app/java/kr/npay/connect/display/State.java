package kr.npay.connect.display;

/** 화면 색의 설정과 지금 상태. 서비스의 Settings(display.hpp)와 같은 차례의 바이트로 주고받는다. */
final class State {
    static final int NEUTRAL = 50, SIZE = 8, MORE = 3;
    /** 카메라로 본 방의 빛: 아직 모름, 보는 중, 앎, 알 수 없었음 */
    static final int UNKNOWN = 0, LOOKING = 1, KNOWN = 2, FAILED = 3;

    int warmth = NEUTRAL, nightWarmth = 75, from = 21 * 60, until = 7 * 60;
    boolean night, ambient;
    /** 설정이 아닌 것: 확인을 기다리는 색이면 전 색으로 돌아가기까지 남은 초, 방의 빛, 그 빛 때문에 더 따뜻해진 정도(차가우면 음수) */
    int seconds, room, shift;

    byte[] bytes() {
        return new byte[] {(byte) warmth, (byte) (night ? 1 : 0), (byte) nightWarmth,
                (byte) (from >> 8), (byte) from, (byte) (until >> 8), (byte) until, (byte) (ambient ? 1 : 0)};
    }

    /** SIZE바이트의 설정과 MORE바이트의 상태를 at부터 읽는다. */
    static State read(byte[] b, int at) {
        State s = new State();
        s.warmth = b[at];
        s.night = b[at + 1] != 0;
        s.nightWarmth = b[at + 2];
        s.from = b[at + 3] << 8 | b[at + 4] & 255;
        s.until = b[at + 5] << 8 | b[at + 6] & 255;
        s.ambient = b[at + 7] != 0;
        s.seconds = b[at + 8];
        s.room = b[at + 9];
        s.shift = (b[at + 10] & 255) - 100;
        return s;
    }

    boolean isOriginal() { return java.util.Arrays.equals(bytes(), new State().bytes()); }
}

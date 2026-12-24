package kr.npay.connect.light;

import java.nio.ByteBuffer;

/** 조명 설정 한 벌. 서비스와 주고받는 17바이트이고, 자리와 값은 templates/light/light.hpp의 Settings와 같다. */
final class Settings {
    static final int SIZE = 17;
    static final int STEADY = 0, RAINBOW = 5, ALTERNATE = 6, BLEND = 7;  // effect의 값
    private static final int BOTH = 3, SAME = 4;  // zones의 비트

    boolean on, quiet;
    int effect, speed, level, zones, when, from, until;
    final int[] color = new int[2];  // 카드 긁는 곳, IC카드 꽂는 곳. 0xRRGGBB

    static Settings read(byte[] bytes) {
        ByteBuffer b = ByteBuffer.wrap(bytes);
        Settings s = new Settings();
        s.on = b.get() == 1;
        s.effect = b.get();
        s.speed = b.get();
        s.level = b.get();
        s.zones = b.get();
        s.when = b.get();
        for (int zone = 0; zone < 2; zone++) s.color[zone] = (b.get() & 255) << 16 | b.getShort() & 0xFFFF;
        s.quiet = b.get() == 1;
        s.from = b.getShort();
        s.until = b.getShort();
        return s;
    }

    byte[] bytes() {
        ByteBuffer b = ByteBuffer.allocate(SIZE).put((byte) (on ? 1 : 0)).put((byte) effect).put((byte) speed).put((byte) level).put((byte) zones).put((byte) when);
        for (int rgb : color) b.put((byte) (rgb >> 16)).putShort((short) rgb);
        return b.put((byte) (quiet ? 1 : 0)).putShort((short) from).putShort((short) until).array();
    }

    boolean usesColor() { return effect != RAINBOW; }

    /** 고른 색 그대로 빛난다. 아니면 색이 스스로 바뀌어서, 고른 색의 이름이 지금 나가는 빛과 다르다. */
    boolean keepsColor() { return effect != RAINBOW && effect != BLEND; }

    boolean usesSpeed() { return effect != STEADY; }

    /** 두 곳 사이의 효과라서 두 곳이 다 켜져 있어야 뜻이 있다. */
    static boolean needsBoth(int effect) { return effect == ALTERNATE || effect == BLEND; }

    boolean isBoth() { return (zones & BOTH) == BOTH; }

    boolean isSame() { return (zones & SAME) != 0; }

    /** 한 곳의 색을 바꾼다. 같은 색으로 켤 때는 두 곳의 값이 늘 같다. */
    void paint(int zone, int rgb) {
        color[zone] = rgb;
        if (isSame()) color[1 - zone] = rgb;
    }

    /** 켜는 곳을 바꾼다. 같은 색으로 켜면 고르고 있던 곳(zone)의 색을 두 곳에 쓴다. */
    void place(int zones, int zone) {
        this.zones = zones;
        paint(zone, color[zone]);
    }
}

package kr.npay.connect.light;

import android.net.LocalSocket;
import android.net.LocalSocketAddress;

import java.io.DataInputStream;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.util.Arrays;

/** 조명을 켜는 프로그램(npay-light)과 주고받는 말. 연결마다 요청 하나, 답 하나다. 기다릴 수 있어서 주 스레드에서 부르지 않는다. */
final class Daemon {
    /** 답은 왔지만 파일이나 LED를 쓰지 못했다. */
    static final class Failed extends IOException { }

    private static final int GET = 1, TRY = 2, SAVE = 3, WATCH = 4;
    private static final byte[] NOTHING = new byte[Settings.SIZE];

    static Settings get() throws IOException { return Settings.read(call(GET, NOTHING)); }

    /** 바로 켠다. save가 아니면 막대를 끄는 동안이라 파일에는 적지 않는다. */
    static void put(byte[] settings, boolean save) throws IOException { call(save ? SAVE : TRY, settings); }

    /** 지금 나가는 색: 두 곳의 r, g, b와, 다른 앱이 쓰고 있는 곳의 비트. */
    static byte[] watch() throws IOException { return call(WATCH, NOTHING); }

    private static byte[] call(int op, byte[] body) throws IOException {
        byte[] answer = new byte[2 + Settings.SIZE];
        try (LocalSocket socket = new LocalSocket()) {
            socket.connect(new LocalSocketAddress("npay-light", LocalSocketAddress.Namespace.RESERVED));
            socket.setSoTimeout(2000);
            socket.getOutputStream().write(ByteBuffer.allocate(answer.length).put((byte) 1).put((byte) op).put(body).array());
            new DataInputStream(socket.getInputStream()).readFully(answer);
        }
        if (answer[1] != 0) throw new Failed();
        return Arrays.copyOfRange(answer, 2, answer.length);
    }
}

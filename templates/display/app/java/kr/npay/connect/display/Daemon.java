package kr.npay.connect.display;

import android.net.LocalSocket;
import android.net.LocalSocketAddress;

import java.io.DataInputStream;
import java.io.IOException;
import java.util.Arrays;

/** 화면 색을 바꾸는 프로그램(npay-display)과 주고받는 말. 연결마다 요청 하나, 답 하나다. 주 스레드에서 부르지 않는다. */
final class Daemon {
    static final int GET = 1, TRY = 2, KEEP = 3, UNDO = 4;

    /** settings는 State.bytes()다. GET과 UNDO는 보지 않는다. */
    static State call(int op, byte[] settings) throws IOException {
        byte[] message = Arrays.copyOf(new byte[] {1, (byte) op}, 2 + State.SIZE + State.MORE);
        System.arraycopy(settings, 0, message, 2, State.SIZE);
        try (LocalSocket socket = new LocalSocket()) {
            socket.connect(new LocalSocketAddress("npay-display", LocalSocketAddress.Namespace.RESERVED));
            socket.setSoTimeout(2000);
            socket.getOutputStream().write(message);
            new DataInputStream(socket.getInputStream()).readFully(message);
        }
        if (message[1] != 0) throw new IOException("status " + message[1]);
        return State.read(message, 2);
    }
}

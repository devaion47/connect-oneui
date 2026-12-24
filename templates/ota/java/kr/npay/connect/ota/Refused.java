package kr.npay.connect.ota;

import java.io.IOException;

/** 다시 해도 달라지지 않는 거절. code는 root 쪽이 npay.update.state에 적는 값이고, 앱은 그 이름의 문구를 보여 준다. */
public final class Refused extends IOException {
    public final String code;
    public final long bytes;  // no_space에서 모자라는 크기

    public Refused(String code) { this(code, 0); }

    public Refused(String code, long bytes) {
        super(code);
        this.code = code;
        this.bytes = bytes;
    }
}

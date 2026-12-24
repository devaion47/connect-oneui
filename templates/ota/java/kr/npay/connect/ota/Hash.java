package kr.npay.connect.ota;

import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;

/** SHA-256과 그 글(소문자 16진수). */
public final class Hash {
    public static MessageDigest sha256() {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException e) {
            throw new IllegalStateException(e);
        }
    }

    public static String of(byte[] data) { return hex(sha256().digest(data)); }

    public static String hex(byte[] bytes) {
        StringBuilder s = new StringBuilder();
        for (byte b : bytes) s.append(Character.forDigit(b >> 4 & 15, 16)).append(Character.forDigit(b & 15, 16));
        return s.toString();
    }
}

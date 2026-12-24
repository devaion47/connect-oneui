package kr.npay.connect.update;

import kr.npay.connect.ota.Hash;
import kr.npay.connect.ota.Refused;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InterruptedIOException;
import java.net.HttpURLConnection;
import java.net.URL;
import java.net.URLConnection;
import java.security.MessageDigest;
import java.util.function.BooleanSupplier;

/** 서버의 파일을 읽는다. 요청에는 파일 이름만 있고 이 단말을 알아볼 것은 없다. */
final class Fetch {
    interface Opener { URLConnection open(URL url) throws IOException; }

    /** 사용자가 멈췄거나 시스템이 작업을 멈췄다. 받은 것은 남는다. */
    static final class Stopped extends InterruptedIOException { }

    private static final int TRIES = 4;

    private static HttpURLConnection open(Opener net, URL url) throws IOException {
        HttpURLConnection c = (HttpURLConnection) net.open(url);
        c.setRequestProperty("User-Agent", "npay-update");  // Android의 기본값에는 모델과 빌드 이름이 있다
        c.setRequestProperty("Accept-Encoding", "identity");
        c.setConnectTimeout(15_000);
        c.setReadTimeout(30_000);
        c.setUseCaches(false);
        return c;
    }

    static byte[] small(Opener net, URL url, int limit) throws IOException {
        HttpURLConnection c = open(net, url);
        c.setRequestProperty("Cache-Control", "no-cache");
        try {
            if (c.getResponseCode() != 200) throw new IOException("HTTP " + c.getResponseCode());
            try (InputStream in = c.getInputStream()) {
                byte[] data = in.readNBytes(limit + 1);
                if (data.length > limit) throw new IOException("too long");
                return data;
            }
        } finally {
            c.disconnect();
        }
    }

    /** 파일 하나를 받는다. 받다 만 것은 이어서 받고, 크기와 해시가 맞아야 제 이름을 준다. */
    static void file(Opener net, URL url, File out, long size, String hash, BooleanSupplier stop) throws IOException {
        if (out.length() == size) return;
        File part = new File(out.getPath() + ".part");
        if (part.length() > size) part.delete();
        for (int failed = 0; part.length() < size; ) {
            long before = part.length();
            try {
                receive(net, url, part, size, stop);
            } catch (Stopped e) {
                throw e;
            } catch (IOException e) {
                failed = part.length() > before ? 1 : failed + 1;
                if (failed >= TRIES) throw e;
                rest(failed);
            }
            if (stop.getAsBoolean()) throw new Stopped();
        }
        if (!hash.equals(hash(part))) {
            part.delete();
            throw new Refused("damaged");
        }
        if (!part.renameTo(out)) throw new IOException("rename");
    }

    private static void receive(Opener net, URL url, File part, long size, BooleanSupplier stop) throws IOException {
        long have = part.length();
        HttpURLConnection c = open(net, url);
        try {
            if (have > 0) c.setRequestProperty("Range", "bytes=" + have + "-");
            int code = c.getResponseCode();
            boolean more = code == 206 && String.valueOf(c.getHeaderField("Content-Range")).startsWith("bytes " + have + "-");
            if (!more && code != 200) throw new IOException("HTTP " + code);
            try (InputStream in = c.getInputStream(); FileOutputStream out = new FileOutputStream(part, more)) {
                byte[] b = new byte[1 << 16];
                long at = more ? have : 0;
                for (int n; (n = in.read(b)) > 0; ) {
                    if (stop.getAsBoolean()) throw new Stopped();
                    at += n;
                    if (at > size) throw new IOException("too long");
                    out.write(b, 0, n);
                }
                out.getFD().sync();
                if (at < size) throw new IOException("short");  // 연결이 끊겼거나 서버의 파일이 목록보다 짧다
            }
        } finally {
            c.disconnect();
        }
    }

    private static void rest(int failed) throws Stopped {
        try {
            Thread.sleep(Long.getLong("npay.rest", 1000) << failed);
        } catch (InterruptedException e) {
            throw new Stopped();
        }
    }

    private static String hash(File f) throws IOException {
        MessageDigest d = Hash.sha256();
        try (InputStream in = new FileInputStream(f)) {
            byte[] b = new byte[1 << 16];
            for (int n; (n = in.read(b)) > 0; ) d.update(b, 0, n);
        }
        return Hash.hex(d.digest());
    }
}

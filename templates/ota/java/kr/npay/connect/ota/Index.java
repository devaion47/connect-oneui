package kr.npay.connect.ota;

import java.nio.charset.StandardCharsets;
import java.security.GeneralSecurityException;
import java.security.KeyFactory;
import java.security.Signature;
import java.security.spec.X509EncodedKeySpec;
import java.util.Base64;
import java.util.HashMap;
import java.util.Map;

/** 서명된 목록(update.txt)과, 이 단말이 그것을 받아도 되는지의 규칙. 앱과 root 쪽이 같은 클래스를 쓴다. 형식은 ota_format.py에 있다. */
public final class Index {
    public static final int LIMIT = 256 << 10;
    private static final String HEAD = "npay-ota-index 1", MARK = "\nsignature.";

    private final Map<String, String> values;

    private Index(Map<String, String> values) { this.values = values; }

    /** 꾸러미 하나. plan은 계획 파일의 SHA-256이고, 파일 이름이기도 하다. */
    public static final class Pack {
        public final String plan;
        public final long planBytes, bytes;

        private Pack(String[] words) throws Refused {
            if (words.length < 3 || !isHash(words[0])) throw new Refused("server");
            plan = words[0];
            planBytes = parse(words[1]);
            bytes = parse(words[2]);
        }
    }

    /** 이미지에 든 키로 서명을 확인하기 전에는 목록의 내용을 보지 않는다. */
    public static Index read(byte[] data, Map<String, byte[]> keys) throws Refused {
        int end = new String(data, StandardCharsets.ISO_8859_1).indexOf(MARK) + 1;
        if (data.length > LIMIT || end <= 0 || !isSigned(data, end, keys)) throw new Refused("signature");
        String[] lines = new String(data, 0, end, StandardCharsets.UTF_8).split("\n");
        if (!lines[0].equals(HEAD)) throw new Refused("needs_pc");
        return new Index(values(lines, 1));
    }

    private static boolean isSigned(byte[] data, int end, Map<String, byte[]> keys) {
        for (String line : new String(data, end, data.length - end, StandardCharsets.ISO_8859_1).split("\n")) {
            int at = line.indexOf('=');
            byte[] key = at < 0 ? null : keys.get(line.substring(MARK.length() - 1, at));
            if (key == null) continue;
            try {
                Signature s = Signature.getInstance("SHA256withRSA");
                s.initVerify(KeyFactory.getInstance("RSA").generatePublic(new X509EncodedKeySpec(key)));
                s.update(data, 0, end);
                if (s.verify(Base64.getDecoder().decode(line.substring(at + 1)))) return true;
            } catch (GeneralSecurityException | IllegalArgumentException e) {
                // 키를 바꾸는 중이면 서명이 둘일 수 있다. 다음 줄을 본다
            }
        }
        return false;
    }

    /** `이름=값` 줄들. 같은 이름이 두 번 나오거나 모양이 다르면 받지 않는다. */
    static Map<String, String> values(String[] lines, int from) throws Refused {
        Map<String, String> values = new HashMap<>();
        for (int i = from; i < lines.length; i++) {
            int at = lines[i].indexOf('=');
            if (at < 1 || values.put(lines[i].substring(0, at), lines[i].substring(at + 1)) != null) throw new Refused("server");
        }
        return values;
    }

    /** own은 지금 도는 이미지의 값이다. 다른 단말이나 ROM의 것은 받지 않고, 삼성 펌웨어가 다르면 PC로 설치해야 한다. */
    public void accept(Release own) throws Refused {
        if (number("version") <= own.version) throw new Refused("not_newer");
        for (String name : new String[] {"device", "rom", "base"})
            if (!text(name).equals(own.values.get(name))) throw new Refused("needs_pc");
    }

    /** 설치된 system의 SHA-256에 꼭 맞는 작은 꾸러미. 없으면 null이다. */
    public Pack delta(String installed) throws Refused {
        String value = values.get("delta." + installed);
        return value == null ? null : new Pack(value.split(" "));
    }

    /** 설치된 버전으로 고른 작은 꾸러미. 앱은 system 전체를 읽지 못해 버전으로 고르고, root 쪽이 SHA-256으로 다시 확인한다. */
    public Pack delta(long version) throws Refused {
        for (Map.Entry<String, String> e : values.entrySet())
            if (e.getKey().startsWith("delta.") && e.getValue().endsWith(" " + version)) return new Pack(e.getValue().split(" "));
        return null;
    }

    /** 전체 꾸러미. 공개한 곳의 목록에는 없다(null). 그때 작은 꾸러미도 없으면 PC로 설치해야 한다. */
    public Pack full() throws Refused { return values.containsKey("full") ? new Pack(text("full").split(" ")) : null; }

    /** 없으면 빈 글이다. 값 안의 \n은 줄바꿈이다. */
    public String text(String name) {
        String value = values.getOrDefault(name, "");
        if (value.indexOf('\\') < 0) return value;
        StringBuilder out = new StringBuilder();
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            if (c == '\\' && i + 1 < value.length()) c = value.charAt(++i) == 'n' ? '\n' : value.charAt(i);
            out.append(c);
        }
        return out.toString();
    }

    public long number(String name) throws Refused { return parse(text(name)); }

    static long parse(String s) throws Refused {
        if (s == null || !s.matches("0|[1-9][0-9]{0,15}")) throw new Refused("server");
        return Long.parseLong(s);
    }

    static boolean isHash(String s) { return s.matches("[0-9a-f]{64}"); }
}

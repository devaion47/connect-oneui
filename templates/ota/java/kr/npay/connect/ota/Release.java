package kr.npay.connect.ota;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.HashMap;
import java.util.Map;

/** 지금 도는 이미지에 빌드가 적어 둔 것: release.txt의 값과, 업데이트에 서명한 키를 알아볼 공개 키(keys/<키 id>.der). */
public final class Release {
    /** 새 system의 이미지를 쓰고도 /data에 남아 있어야 하는 크기. */
    public static final long SPARE = Long.getLong("npay.spare", 1L << 30);

    public final Map<String, String> values;
    public final Map<String, byte[]> keys = new HashMap<>();
    public final long version;

    public Release(File folder) throws IOException {
        byte[] text = Files.readAllBytes(new File(folder, "release.txt").toPath());
        values = Index.values(new String(text, StandardCharsets.UTF_8).split("\n"), 0);
        version = Index.parse(values.get("version"));
        File[] files = new File(folder, "keys").listFiles();
        for (File f : files == null ? new File[0] : files) keys.put(f.getName().replace(".der", ""), Files.readAllBytes(f.toPath()));
    }
}

package kr.npay.connect.update;

import java.io.File;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.StandardCopyOption;

/** root 쪽(npay-ota)과 주고받는 길. 부탁은 이 앱의 폴더에 파일 하나로 하고, 답은 시스템 속성으로 온다. */
final class Root {
    /** action은 install이나 restart, index는 사용자가 본 목록의 SHA-256이다. root 쪽은 이름이 바뀌는 순간 알아챈다. */
    static void ask(File box, String action, String index) throws IOException {
        File tmp = new File(box, "request.tmp");
        Files.write(tmp.toPath(), ("npay-update-request 1\naction=" + action + "\nindex=" + index + "\n").getBytes(StandardCharsets.US_ASCII));
        Files.move(tmp.toPath(), new File(box, "request").toPath(), StandardCopyOption.ATOMIC_MOVE);
    }

    /** idle | installing 퍼센트 | restart | finishing 퍼센트 | failed 까닭 때 모자란크기. 켜진 직후에는 빈 글 하나다. */
    static String[] state() { return property("npay.update.state").split(" "); }

    /** ok|returned 옛버전 새버전 때. 무선으로 업데이트한 적이 없으면 빈 글 하나다. */
    static String[] last() { return property("persist.npay.update.last").split(" "); }

    /** system이 /data의 이미지로 돌고 있다: 새 버전을 시험하는 중이거나, 업데이트가 끝나고 아직 다시 켜지 않았다. */
    static boolean isOnImage() { return property("ro.npay.image_running").equals("1"); }

    private static String property(String name) {
        try {
            return (String) Class.forName("android.os.SystemProperties").getMethod("get", String.class).invoke(null, name);
        } catch (ReflectiveOperationException e) {
            throw new IllegalStateException(e);
        }
    }
}

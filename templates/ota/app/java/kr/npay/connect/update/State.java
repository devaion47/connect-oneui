package kr.npay.connect.update;

/** 화면이 보여 줄 값 한 벌. Updater가 채우고 Screen이 그린다. */
final class State {
    enum Kind { UNKNOWN, CHECKING, CURRENT, AVAILABLE, DOWNLOADING, PAUSED, WAITING, READY, INSTALLING, RESTART, FINISHING }

    Kind kind = Kind.UNKNOWN;
    String problem = "", version = "", base = "", patch = "", newVersion = "", notes = "";
    long have, total, download, missing, checked;
    int percent;  // root 쪽이 알려 준 진행
    boolean onImage;  // 업데이트는 끝났지만 아직 다시 켜지 않아 이미지가 /data를 차지하고 있다
    String[] last = {};
}

package kr.npay.connect.light;

import android.service.quicksettings.Tile;
import android.service.quicksettings.TileService;

import java.io.IOException;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** 빠른 설정의 타일. 누르면 켜고 끄고, 길게 누르면 LightActivity가 열린다. */
public final class LightTile extends TileService {
    private final ExecutorService worker = Executors.newSingleThreadExecutor();

    @Override public void onStartListening() { worker.execute(() -> show(false)); }

    @Override public void onClick() { worker.execute(() -> show(true)); }

    @Override public void onDestroy() {
        worker.shutdown();
        super.onDestroy();
    }

    private void show(boolean flip) {
        Tile tile = getQsTile();
        try {
            Settings s = Daemon.get();
            if (flip) {
                s.on = !s.on;
                Daemon.put(s.bytes(), true);
            }
            tile.setState(s.on ? Tile.STATE_ACTIVE : Tile.STATE_INACTIVE);
        } catch (IOException e) {
            tile.setState(Tile.STATE_UNAVAILABLE);
        }
        tile.updateTile();
    }
}

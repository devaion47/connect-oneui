package kr.npay.connect.hwtest

import android.Manifest
import android.app.AlertDialog
import android.bluetooth.BluetoothAdapter
import android.bluetooth.BluetoothDevice
import android.bluetooth.BluetoothManager
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.IntentFilter
import android.graphics.Canvas
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Matrix
import android.graphics.Paint
import android.graphics.Shader
import android.graphics.SurfaceTexture
import android.hardware.Sensor
import android.hardware.SensorEvent
import android.hardware.SensorEventListener
import android.hardware.SensorManager
import android.hardware.camera2.CameraCaptureSession
import android.hardware.camera2.CameraCharacteristics
import android.hardware.camera2.CameraDevice
import android.hardware.camera2.CameraManager
import android.hardware.camera2.params.OutputConfiguration
import android.hardware.camera2.params.SessionConfiguration
import android.media.AudioAttributes
import android.media.AudioFormat
import android.media.AudioManager
import android.media.AudioRecord
import android.media.AudioTrack
import android.media.MediaRecorder
import android.net.wifi.WifiManager
import android.os.SystemClock
import android.provider.Settings
import android.util.Size
import android.view.Gravity
import android.view.MotionEvent
import android.view.Surface
import android.view.TextureView
import android.view.View
import android.view.ViewGroup
import android.widget.FrameLayout
import android.widget.TextView
import kr.npay.connect.Failure
import kr.npay.connect.LedZone
import kr.npay.connect.NpayHardware
import kr.npay.connect.ReaderException
import kr.npay.connect.RfType
import java.io.IOException
import java.util.concurrent.atomic.AtomicBoolean
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.log10
import kotlin.math.max
import kotlin.math.roundToInt
import kotlin.math.sin

/** 점검 항목 목록. 카메라는 단말의 카메라마다 한 항목이라 전체 개수는 단말에 따라 다르다. */
fun buildItems(cameras: List<Item>): List<Item> = buildList {
    val sound = tr("소리와 무선", "Sound and wireless")
    add(Item("audio", sound, "audio", tr("스피커·마이크", "Speaker and mic"), ::audio))
    add(Item("bluetooth", sound, "bt", tr("블루투스", "Bluetooth"), ::bluetooth))
    add(Item("wifi", sound, "wifi", "Wi-Fi", ::wifi))
    val display = tr("화면", "Display")
    add(Item("screen", display, "screen", tr("색과 불량 화소", "Colors and dead pixels"), ::screen))
    add(Item("touch", display, "touch", tr("터치", "Touch"), ::touch))
    add(Item("accel", sensors(), "acc", tr("가속도", "Accelerometer"), ::accelerometer))
    add(Item("light", sensors(), "light", tr("조도", "Light"), ::lightSensor))
    addAll(cameras)
    val reader = tr("카드 리더", "Card reader")
    add(Item("module", reader, "module", tr("리더 모듈", "Reader module"), ::module))
    add(Item("ic", reader, "ic", tr("IC 카드", "IC card"), ::ic))
    add(Item("msr", reader, "msr", tr("마그네틱 카드", "Magnetic stripe"), ::msr))
    add(Item("rf", reader, "rf", tr("비접촉 카드", "Contactless card"), ::rf))
    add(Item("led", reader, "led", "LED", ::led))
}

private fun sensors() = tr("센서와 카메라", "Sensors and cameras")

// ---- 공통 ----

private fun ok(conclusion: String, facts: List<Pair<String, String>> = emptyList()) = Outcome(Verdict.OK, conclusion, facts)

private fun fail(conclusion: String, facts: List<Pair<String, String>> = emptyList(), hint: String = "", extra: Extra? = null) =
    Outcome(Verdict.FAIL, conclusion, facts, hint, extra)

private fun absent() = Outcome(Verdict.SKIP, tr("이 기기에는 없어요.", "This device does not have it."))

private fun noPermission() = fail(tr("권한을 허용하지 않았어요.", "Permission was not granted."),
    hint = tr("설정에서 이 앱의 권한을 허용한 뒤 다시 시도해 주세요.", "Allow the permission in Settings, then try again."))

/** 음수에는 시안처럼 진짜 빼기 기호(−)를 쓴다. */
private fun dbm(value: Int) = (if (value < 0) "−${-value}" else "$value") + " dBm"

private fun count(n: Int) = tr("${n}개", "$n")

private const val SKIPPED_KO = "건너뛰었어요"
private const val SKIPPED_EN = "Skipped"

/** 항목을 떠나면 저절로 풀리는 방송 수신기. */
private fun Step.listen(vararg actions: String, onReceive: (Intent) -> Unit) {
    val receiver = object : BroadcastReceiver() {
        override fun onReceive(context: Context, intent: Intent) { if (alive) onReceive(intent) }
    }
    activity.registerReceiver(receiver, IntentFilter().apply { actions.forEach(::addAction) }, Context.RECEIVER_EXPORTED)
    onLeave { activity.unregisterReceiver(receiver) }
}

/** 리더 호출은 MainActivity.reader 한 스레드에서 차례로 돈다. */
private fun <T> Step.onReader(task: () -> T, then: (Result<T>) -> Unit) {
    activity.reader.execute { val r = runCatching(task); post { then(r) } }
}

// ---- 스피커·마이크 ----

private const val RATE = 16000

/** 1kHz를 3초 내면서 녹음하고, 1kHz 세기가 소리 내기 전 잡음보다 12dB 이상 크면 성공. */
private fun audio(step: Step) {
    if (!step.granted(Manifest.permission.RECORD_AUDIO)) return step.result(noPermission())
    step.running(tr("1 kHz 소리를 내면서 마이크로 듣는 중이에요", "Playing a 1 kHz tone and listening with the mic"))
    val stop = AtomicBoolean(false)
    step.onLeave { stop.set(true) }
    val manager = step.activity.getSystemService(AudioManager::class.java)
    step.io({ toneAboveNoise(manager, stop) }) { r ->
        r.fold({ db ->
            val d = db.roundToInt()
            val facts = listOf(tr("1 kHz 소리", "1 kHz tone") to
                if (d > 0) tr("잡음보다 $d dB 큼", "$d dB above noise") else tr("잡음과 구분되지 않음", "Not above noise"),
                tr("재생 시간", "Played for") to tr("3초", "3 s"))
            step.result(if (db >= 12) ok(tr("스피커와 마이크에 이상이 없어요.", "The speaker and mic work."), facts)
                        else fail(tr("마이크에 1 kHz 소리가 잡히지 않았어요.", "The mic did not pick up the 1 kHz tone."), facts,
                                  tr("소리가 들렸다면 마이크를, 들리지 않았다면 스피커를 확인해 보세요.",
                                     "If you heard the tone, check the mic; if not, check the speaker.")))
        }, { e ->
            step.result(fail(tr("소리를 재지 못했어요.", "Could not measure the sound."), hint = e.message.orEmpty()))
        })
    }
}

/** 100ms 블록마다 1kHz의 Goertzel 세기를 구한다. 잡음은 소리 내기 전 0.5초, 신호는 재생 중간 블록들의 중앙값. */
private fun toneAboveNoise(manager: AudioManager, stop: AtomicBoolean): Double {
    val stream = AudioManager.STREAM_MUSIC
    val before = manager.getStreamVolume(stream)
    val target = (manager.getStreamMaxVolume(stream) * 0.6).roundToInt()
    val raise = before < target
    if (raise) runCatching { manager.setStreamVolume(stream, target, 0) }  // 소리가 꺼져 있어도 들리게 잠깐 올린다
    val block = RATE / 10
    val minimum = AudioRecord.getMinBufferSize(RATE, AudioFormat.CHANNEL_IN_MONO, AudioFormat.ENCODING_PCM_16BIT)
    val record = AudioRecord(MediaRecorder.AudioSource.MIC, RATE, AudioFormat.CHANNEL_IN_MONO,
        AudioFormat.ENCODING_PCM_16BIT, max(minimum, block * 4) * 2)
    val tone = ShortArray(RATE * 3) { (sin(2 * PI * 1000 * it / RATE) * 12000).toInt().toShort() }
    val track = AudioTrack.Builder()
        .setAudioAttributes(AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
            .setContentType(AudioAttributes.CONTENT_TYPE_SONIFICATION).build())
        .setAudioFormat(AudioFormat.Builder().setSampleRate(RATE).setEncoding(AudioFormat.ENCODING_PCM_16BIT)
            .setChannelMask(AudioFormat.CHANNEL_OUT_MONO).build())
        .setTransferMode(AudioTrack.MODE_STATIC)
        .setBufferSizeInBytes(tone.size * 2)
        .build()
    val noise = ArrayList<Double>()
    val signal = ArrayList<Double>()
    try {
        check(record.state == AudioRecord.STATE_INITIALIZED) { tr("마이크를 열지 못했어요.", "Could not open the mic.") }
        val chunk = ShortArray(block)
        fun next(): Double {
            var done = 0
            while (done < block) {
                if (stop.get()) throw InterruptedException()
                val n = record.read(chunk, done, block - done)
                check(n > 0) { "AudioRecord.read $n" }
                done += n
            }
            return goertzel(chunk, 1000.0)
        }
        record.startRecording()
        repeat(5) { noise += next() }
        track.write(tone, 0, tone.size)
        track.play()
        // 재생이 늦게 시작하고 일찍 끝나는 것을 감안해 앞 0.4초와 뒤 0.4초는 버린다.
        repeat(30) { i -> next().let { if (i in 4..25) signal += it } }
    } finally {
        runCatching { record.stop() }
        record.release()
        runCatching { track.stop() }
        track.release()
        if (raise) runCatching { manager.setStreamVolume(stream, before, 0) }
    }
    val floor = noise.sorted()[noise.size / 2]
    val level = signal.sorted()[signal.size / 2]
    return 10 * log10(max(level, 1e-14) / max(floor, 1e-14))
}

/** 한 주파수의 세기(정규화한 |X|²/N²). */
private fun goertzel(x: ShortArray, freq: Double): Double {
    val k = 2 * cos(2 * PI * freq / RATE)
    var s1 = 0.0
    var s2 = 0.0
    for (v in x) {
        val s = v / 32768.0 + k * s1 - s2
        s2 = s1
        s1 = s
    }
    return (s1 * s1 + s2 * s2 - k * s1 * s2) / (x.size.toDouble() * x.size)
}

// ---- 블루투스 ----

/** 약 12초 주변 기기를 찾아 하나라도 찾으면 성공. */
private fun bluetooth(step: Step) {
    if (!step.granted(Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_CONNECT)) return step.result(noPermission())
    val adapter = step.activity.getSystemService(BluetoothManager::class.java)?.adapter ?: return step.result(absent())
    if (!adapter.isEnabled) {
        return step.result(fail(tr("블루투스가 꺼져 있어요.", "Bluetooth is off."),
            hint = tr("켠 뒤 다시 시도를 눌러 주세요.", "Turn it on, then tap Try again."),
            extra = Extra(tr("블루투스 켜기", "Turn on Bluetooth")) {
                step.activity.startActivity(Intent(BluetoothAdapter.ACTION_REQUEST_ENABLE))
            }))
    }
    step.running(tr("주변 기기를 찾는 중이에요", "Looking for nearby devices"))
    val seen = HashMap<String, Int>()
    val started = SystemClock.elapsedRealtime()
    fun finish() {
        runCatching { adapter.cancelDiscovery() }
        if (seen.isEmpty()) {
            step.result(fail(tr("주변에서 블루투스 기기를 찾지 못했어요.", "No Bluetooth devices found nearby."),
                listOf(tr("찾은 기기", "Devices found") to count(0)),
                tr("근처에 블루투스를 켠 휴대폰을 두고 다시 시도해 보세요.", "Put a phone with Bluetooth on nearby and try again.")))
        } else {
            val facts = mutableListOf(tr("찾은 기기", "Devices found") to count(seen.size))
            seen.values.filter { it != Short.MIN_VALUE.toInt() }.maxOrNull()?.let {
                facts += tr("가장 가까운 기기", "Closest device") to dbm(it)
            }
            step.result(ok(tr("블루투스에 이상이 없어요.", "Bluetooth works."), facts))
        }
    }
    step.listen(BluetoothDevice.ACTION_FOUND, BluetoothAdapter.ACTION_DISCOVERY_FINISHED) { intent ->
        when (intent.action) {
            BluetoothDevice.ACTION_FOUND -> {
                val device = intent.getParcelableExtra(BluetoothDevice.EXTRA_DEVICE, BluetoothDevice::class.java)
                val rssi = intent.getShortExtra(BluetoothDevice.EXTRA_RSSI, Short.MIN_VALUE).toInt()
                if (device != null) seen[device.address] = max(rssi, seen[device.address] ?: Int.MIN_VALUE)
            }
            // 앞서 돌던 검색이 끝났다는 알림이 바로 올 수 있어 3초 뒤의 것만 믿는다.
            BluetoothAdapter.ACTION_DISCOVERY_FINISHED ->
                if (SystemClock.elapsedRealtime() - started > 3000) finish()
        }
    }
    step.onLeave { runCatching { adapter.cancelDiscovery() } }
    val scanning = try { adapter.startDiscovery() } catch (e: SecurityException) { false }
    if (!scanning) return step.result(fail(tr("검색을 시작하지 못했어요.", "Could not start scanning.")))
    step.later(12_500) { finish() }
}

// ---- Wi-Fi ----

/** 주변 네트워크를 찾아 하나라도 있으면 성공. 가장 센 네트워크 이름과 세기를 보여 준다. */
private fun wifi(step: Step) {
    if (!step.granted(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.NEARBY_WIFI_DEVICES)) {
        return step.result(noPermission())
    }
    val wifi = step.activity.applicationContext.getSystemService(WifiManager::class.java) ?: return step.result(absent())
    if (!wifi.isWifiEnabled) {
        return step.result(fail(tr("Wi-Fi가 꺼져 있어요.", "Wi-Fi is off."),
            hint = tr("켠 뒤 다시 시도를 눌러 주세요.", "Turn it on, then tap Try again."),
            extra = Extra(tr("Wi-Fi 켜기", "Turn on Wi-Fi")) { step.activity.startActivity(Intent(Settings.Panel.ACTION_WIFI)) }))
    }
    step.running(tr("주변 네트워크를 찾는 중이에요", "Looking for nearby networks"))
    fun finish() {
        val results = try { wifi.scanResults } catch (e: SecurityException) { return step.result(noPermission()) }
        val best = results.maxByOrNull { it.level }
        if (best == null) {
            step.result(fail(tr("주변에서 Wi-Fi 네트워크를 찾지 못했어요.", "No Wi-Fi networks found nearby."),
                listOf(tr("찾은 네트워크", "Networks found") to count(0)),
                tr("공유기 가까이에서 다시 시도해 보세요.", "Try again near a router.")))
        } else {
            val name = best.wifiSsid?.toString()?.removeSurrounding("\"")?.ifEmpty { null } ?: tr("이름 없음", "No name")
            step.result(ok(tr("Wi-Fi에 이상이 없어요.", "Wi-Fi works."), listOf(
                tr("찾은 네트워크", "Networks found") to count(results.size),
                tr("가장 강한 신호", "Strongest") to "$name ${dbm(best.level)}")))
        }
    }
    step.listen(WifiManager.SCAN_RESULTS_AVAILABLE_ACTION) { finish() }
    // 잦은 검색은 막혀 false가 온다. 그때는 마지막 검색 결과로 판정한다.
    @Suppress("DEPRECATION") val started = wifi.startScan()
    step.later(if (started) 10_000 else 1_500) { finish() }
}

// ---- 센서 ----

/** 센서 값을 실시간으로 보여 주고 사람이 예/아니요로 답한다. 센서가 없으면 "이 기기에는 없어요"로 제외. */
private fun sensorCheck(step: Step, type: Int, text: String, question: String, noReason: String, format: (FloatArray) -> String) {
    val manager = step.activity.getSystemService(SensorManager::class.java)
    val sensor = manager?.getDefaultSensor(type) ?: return step.result(absent())
    val readout = step.activity.text("–", 44f, 600, lineHeight = 1.2f).apply { gravity = Gravity.CENTER }
    var shown = 0L
    val listener = object : SensorEventListener {
        override fun onSensorChanged(event: SensorEvent) {
            val now = SystemClock.elapsedRealtime()
            if (now - shown < 150) return
            shown = now
            readout.text = format(event.values)
        }

        override fun onAccuracyChanged(sensor: Sensor, accuracy: Int) {}
    }
    manager.registerListener(listener, sensor, SensorManager.SENSOR_DELAY_UI)
    step.onLeave { manager.unregisterListener(listener) }
    step.ask(text, readout, question, noReason)
}

private fun accelerometer(step: Step) = sensorCheck(step, Sensor.TYPE_ACCELEROMETER,
    tr("평평한 곳에 두면 한 축이 약 9.8, 나머지는 0에 가까워요. 기기를 세우거나 눕혀 보세요.",
       "Lying flat, one axis reads about 9.8 and the others near 0. Stand the device up or tilt it."),
    tr("9.8이 다른 축으로 옮겨 갔나요?", "Did 9.8 move to another axis?"),
    tr("기울여도 값이 바뀌지 않았어요", "The values did not follow the tilt")) { "x  %.1f\ny  %.1f\nz  %.1f".format(it[0], it[1], it[2]) }

private fun lightSensor(step: Step) = sensorCheck(step, Sensor.TYPE_LIGHT,
    tr("손으로 센서를 가리면 0 가까이 내려가고, 밝은 조명에 대면 올라가요.",
       "Cover the sensor with your hand and it drops near 0. Hold it toward a bright light and it rises."),
    tr("가리고 뗄 때 값이 따라 바뀌었나요?", "Did the value follow when you covered it?"),
    tr("가려도 값이 바뀌지 않았어요", "The value did not change when covered")) { "%.0f lx".format(it[0]) }

// ---- 카메라 ----

/** 카메라마다 한 항목. 카메라가 없으면 "카메라" 한 항목을 제외로 남긴다. */
fun cameraItems(activity: MainActivity): List<Item> {
    val manager = activity.getSystemService(CameraManager::class.java)
    val ids = runCatching { manager.cameraIdList.toList() }.getOrDefault(emptyList())
    if (ids.isEmpty()) return listOf(Item("camera", sensors(), "camera", tr("카메라", "Camera")) { it.result(absent()) })
    val names = ids.map { id ->
        when (runCatching { manager.getCameraCharacteristics(id).get(CameraCharacteristics.LENS_FACING) }.getOrNull()) {
            CameraCharacteristics.LENS_FACING_FRONT -> tr("앞 카메라", "Front camera")
            CameraCharacteristics.LENS_FACING_BACK -> tr("뒤 카메라", "Back camera")
            else -> tr("카메라", "Camera")
        }
    }
    return ids.mapIndexed { i, id ->
        val name = when {
            ids.size == 1 -> tr("카메라", "Camera")
            names.count { it == names[i] } > 1 -> "${names[i]} $id"
            else -> names[i]
        }
        Item("camera.$id", sensors(), "camera", name) { camera(it, manager, id) }
    }
}

/** 미리보기를 띄우고 사람이 예/아니요로 답한다. */
private fun camera(step: Step, manager: CameraManager, id: String) {
    if (!step.granted(Manifest.permission.CAMERA)) return step.result(noPermission())
    val activity = step.activity
    val preview = TextureView(activity)
    val frame = FrameLayout(activity).apply {
        background = shape(Color.BLACK, activity.dpf(24))
        clipToOutline = true
        addView(preview)
        layoutParams = FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT)
    }
    var device: CameraDevice? = null
    var session: CameraCaptureSession? = null
    step.onLeave {
        session?.close()
        device?.close()
    }
    val broken = { step.result(fail(tr("카메라를 열지 못했어요.", "Could not open the camera."))) }

    fun start(camera: CameraDevice) {
        val characteristics = manager.getCameraCharacteristics(id)
        val sizes = characteristics.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP)
            ?.getOutputSizes(SurfaceTexture::class.java)?.toList().orEmpty()
        val size = sizes.filter { it.width <= 1280 && it.height <= 720 }.maxByOrNull { it.width * it.height }
            ?: sizes.minByOrNull { it.width * it.height } ?: Size(640, 480)
        val texture = preview.surfaceTexture ?: return
        texture.setDefaultBufferSize(size.width, size.height)
        fitCenterCrop(preview, size, characteristics.get(CameraCharacteristics.SENSOR_ORIENTATION) ?: 0)
        val surface = Surface(texture)
        val request = camera.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW).apply { addTarget(surface) }.build()
        camera.createCaptureSession(SessionConfiguration(SessionConfiguration.SESSION_REGULAR,
            listOf(OutputConfiguration(surface)), activity.mainExecutor, object : CameraCaptureSession.StateCallback() {
                override fun onConfigured(s: CameraCaptureSession) {
                    if (!step.alive) return s.close()
                    session = s
                    s.setRepeatingRequest(request, null, activity.main)
                }

                override fun onConfigureFailed(s: CameraCaptureSession) = broken()
            }))
    }

    fun open() {
        try {
            manager.openCamera(id, activity.mainExecutor, object : CameraDevice.StateCallback() {
                override fun onOpened(camera: CameraDevice) {
                    if (!step.alive) return camera.close()
                    device = camera
                    runCatching { start(camera) }.onFailure { broken() }
                }

                override fun onDisconnected(camera: CameraDevice) = camera.close()

                override fun onError(camera: CameraDevice, error: Int) {
                    camera.close()
                    broken()
                }
            })
        } catch (e: Exception) {
            broken()
        }
    }
    preview.surfaceTextureListener = object : TextureView.SurfaceTextureListener {
        override fun onSurfaceTextureAvailable(texture: SurfaceTexture, width: Int, height: Int) { if (step.alive) open() }
        override fun onSurfaceTextureSizeChanged(texture: SurfaceTexture, width: Int, height: Int) {}
        override fun onSurfaceTextureDestroyed(texture: SurfaceTexture) = true
        override fun onSurfaceTextureUpdated(texture: SurfaceTexture) {}
    }
    step.ask(tr("카메라가 비추는 모습이 아래에 나와요. 렌즈 앞에서 손을 움직여 보세요.",
                "The camera's view appears below. Move your hand in front of the lens."), frame,
        tr("미리보기가 또렷하게 움직였나요?", "Was the preview clear and moving?"),
        tr("미리보기가 제대로 나오지 않았어요", "The preview did not show properly"))
}

/** 미리보기를 늘이지 않고 가운데를 잘라 채운다. 단말의 기본 방향은 세로이고, 화면을 돌렸으면 그만큼 되돌려 세운다. */
private fun fitCenterCrop(view: TextureView, size: Size, orientation: Int) {
    view.post {
        val vw = view.width.toFloat()
        val vh = view.height.toFloat()
        if (vw == 0f || vh == 0f) return@post
        val turn = view.display?.rotation ?: Surface.ROTATION_0
        val (cw, ch) = if (orientation % 180 == 90) size.height to size.width else size.width to size.height
        val (seenW, seenH) = if (turn % 2 == 1) ch to cw else cw to ch
        val scale = max(vw / seenW, vh / seenH)
        view.setTransform(Matrix().apply {
            setScale(cw * scale / vw, ch * scale / vh, vw / 2, vh / 2)
            postRotate(-90f * turn, vw / 2, vh / 2)
        })
    }
}

// ---- 화면 ----

/** 화면 전체를 단색 여섯 가지와 회색 계조로 채운다. 누르면 다음, 다 보면 묻는다. */
private fun screen(step: Step) {
    val activity = step.activity
    val colors = intArrayOf(Color.BLACK, Color.WHITE, Color.RED, Color.GREEN, Color.BLUE, Color.GRAY)
    var index = 0
    val pattern = object : View(activity) {
        private val paint = Paint()
        override fun onDraw(canvas: Canvas) {
            if (index < colors.size) return canvas.drawColor(colors[index])
            paint.shader = LinearGradient(0f, 0f, width.toFloat(), 0f, Color.BLACK, Color.WHITE, Shader.TileMode.CLAMP)
            canvas.drawRect(0f, 0f, width.toFloat(), height.toFloat(), paint)
        }
    }
    val chip = chip(activity, tr("누르면 다음 화면으로 넘어가요", "Tap for the next pattern"))
    lateinit var ask: () -> Unit
    val frame = FrameLayout(activity).apply {
        addView(pattern)
        addView(chip, chipParams(activity))
        contentDescription = tr("화면 점검. 누르면 다음 화면으로 넘어가요.", "Screen check. Tap for the next pattern.")
        setOnClickListener {
            chip.visibility = View.GONE
            index++
            if (index > colors.size) ask() else pattern.invalidate()
        }
    }
    fun show() {
        index = 0
        chip.visibility = View.VISIBLE
        pattern.invalidate()
        step.fullScreen(frame) { ask() }
    }
    ask = {
        step.ask(tr("단색 여섯 가지와 회색 계조를 차례로 봤어요.", "You saw six solid colors and a gray ramp."), null,
            tr("얼룩, 줄, 불량 화소가 없었나요?", "Were there no stains, lines or dead pixels?"),
            tr("얼룩, 줄, 불량 화소가 보였어요", "Stains, lines or dead pixels were seen"),
            activity.link(tr("다시 보기", "Show again"), C.accent) { show() })
    }
    show()
}

/** 전체 화면 위의 어두운 안내 칩(14sp 흰 글자, 반지름 20dp). */
private fun chip(context: Context, value: String): TextView = context.text(value, 14f, 400, Color.WHITE).apply {
    background = shape(0xD116181C.toInt(), context.dpf(20))
    setPadding(context.dp(16), context.dp(9), context.dp(16), context.dp(9))
}

private fun chipParams(context: Context) = FrameLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT,
    ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.CENTER_HORIZONTAL or Gravity.TOP).apply { topMargin = context.dp(40) }

// ---- 터치 ----

/** 화면 전체를 8×13 칸으로 나눠, 손가락이 지나간 칸을 녹색으로 채운다. 다 채우면 성공. */
private fun touch(step: Step) {
    val activity = step.activity
    lateinit var chip: TextView
    val grid = TouchGrid(activity) { left ->
        chip.text = tr("남은 칸 ${left}개, 손가락으로 모든 칸을 채워 주세요", "$left cells left. Fill every cell with your finger")
        if (left == 0) step.later(300) { step.answer(Verdict.OK, "") }
    }
    chip = chip(activity, "")
    grid.report()
    val frame = FrameLayout(activity).apply {
        addView(grid)
        addView(chip, chipParams(activity))
    }
    // 시안의 칩은 터치를 막지 않는다.
    chip.isClickable = false
    step.fullScreen(frame) {
        val dialog = AlertDialog.Builder(activity, if (C.dark) android.R.style.Theme_DeviceDefault_Dialog_Alert
                                                   else android.R.style.Theme_DeviceDefault_Light_Dialog_Alert)
            .setTitle(tr("터치 점검을 그만할까요?", "Stop the touch check?"))
            .setMessage(tr("남은 칸이 ${grid.remaining}개 있어요.", "${grid.remaining} cells are left."))
            .setPositiveButton(tr("실패로 남기기", "Mark as failed")) { _, _ ->
                step.answer(Verdict.FAIL, tr("칸을 모두 채우지 못했어요 (남은 칸 ${grid.remaining}개)",
                    "Not every cell responded (${grid.remaining} left)"))
            }
            .setNeutralButton(tr("건너뛰기", "Skip")) { _, _ -> step.skip(tr(SKIPPED_KO, SKIPPED_EN)) }
            .setNegativeButton(tr("계속하기", "Keep going"), null)
            .create()
        step.onLeave { dialog.dismiss() }
        dialog.show()
    }
}

private class TouchGrid(context: Context, val onChange: (Int) -> Unit) : View(context) {
    private val cols = 8
    private val rows = 13
    private val filled = BooleanArray(cols * rows)
    private val fill = Paint()
    private val edge = Paint().apply { style = Paint.Style.STROKE }
    val remaining get() = filled.count { !it }

    fun report() = onChange(remaining)

    init { contentDescription = tr("터치 칸", "Touch grid") }

    private fun mark(x: Float, y: Float): Boolean {
        if (width == 0 || height == 0) return false
        val c = (x / width * cols).toInt().coerceIn(0, cols - 1)
        val r = (y / height * rows).toInt().coerceIn(0, rows - 1)
        val i = r * cols + c
        if (filled[i]) return false
        filled[i] = true
        return true
    }

    override fun onTouchEvent(event: MotionEvent): Boolean {
        var changed = false
        for (p in 0 until event.pointerCount) {
            for (h in 0 until event.historySize) changed = mark(event.getHistoricalX(p, h), event.getHistoricalY(p, h)) || changed
            changed = mark(event.getX(p), event.getY(p)) || changed
        }
        if (changed) {
            invalidate()
            report()
        }
        return true
    }

    override fun onDraw(canvas: Canvas) {
        val cw = width.toFloat() / cols
        val ch = height.toFloat() / rows
        edge.color = C.card
        edge.strokeWidth = context.dpf(1)
        for (i in filled.indices) {
            val x = (i % cols) * cw
            val y = (i / cols) * ch
            fill.color = if (filled[i]) C.accent else C.track
            canvas.drawRect(x, y, x + cw, y + ch, fill)
            canvas.drawRect(x, y, x + cw, y + ch, edge)
        }
    }
}

// ---- 카드 리더 ----

private val hardware = NpayHardware()

/** 카드가 아직 닿지 않았다는 뜻. 기다리는 동안 다시 묻는다. */
private class NoCard : Exception()

private fun failureText(e: Throwable): String = when (e) {
    is ReaderException -> when (e.reason) {
        Failure.TIMEOUT -> tr("리더가 제때 답하지 않았어요.", "The reader did not answer in time.")
        Failure.BUSY -> tr("리더가 다른 요청을 처리하고 있어요.", "The reader is busy with another request.")
        Failure.IDENTITY -> tr("모듈 응답이 예상과 달라요.", "The module's answer was unexpected.")
        Failure.RECOVERY -> tr("중단된 점검이 남아 있어요.", "An interrupted check is left over.")
        else -> tr("리더 응답을 읽지 못했어요 (${e.reason.name}).", "Could not read the reader's answer (${e.reason.name}).")
    }
    else -> tr("리더 서비스에 연결할 수 없어요.", "Cannot reach the reader service.")
}

/** 리더 실패 결과. 결과 화면에 "리더 복구"(중단된 점검 정리와 모듈 재확인)를 보조 버튼으로 둔다. */
private fun readerFailure(step: Step, e: Throwable) = fail(failureText(e),
    hint = tr("리더 복구를 누른 뒤 다시 시도해 보세요.", "Tap Recover reader, then try again."),
    extra = Extra(tr("리더 복구", "Recover reader")) { note ->
        note(tr("복구하는 중이에요…", "Recovering…"))
        step.activity.reader.execute {
            val r = runCatching { hardware.verifyRecovery() }
            note(r.fold({ tr("리더를 복구했어요. 다시 시도를 눌러 주세요.", "Reader recovered. Tap Try again.") },
                        { tr("복구하지 못했어요. ", "Could not recover. ") + failureText(it) }))
        }
    })

/** 모듈 확인: 정상 모드 응답의 모델과 펌웨어 빌드를 읽으면 성공. */
private fun module(step: Step) {
    step.running(tr("리더 모듈에 묻는 중이에요", "Asking the reader module"))
    step.onReader({ hardware.verifyModule() }) { r ->
        step.result(r.fold({ ok(tr("리더 모듈에 이상이 없어요.", "The reader module works."), listOf(tr("모듈", "Module") to it)) },
                           { readerFailure(step, it) }))
    }
}

private val retryable = setOf(Failure.TIMEOUT, Failure.FRAME)

/**
 * 카드 항목의 공통 흐름: 25초 고리를 띄우고, 그동안 리더에 되풀이해 묻는다.
 * 카드가 아직 없다는 응답(시간 초과, 프레임 오류, 빈 결과)은 다시 묻고, 다른 오류는 바로 실패로 남긴다.
 * 카드 내용은 다루지 않고 길이와 종류만 본다.
 */
private fun card(step: Step, text: String, criteria: String, done: String, timeoutFacts: List<Pair<String, String>>,
                 timeoutHint: String, read: () -> List<Pair<String, String>>) {
    val stop = AtomicBoolean(false)
    step.onLeave { stop.set(true) }
    val deadline = SystemClock.elapsedRealtime() + 25_000
    step.waiting(text, 25, criteria) {
        step.result(fail(tr("25초 안에 카드를 읽지 못했어요.", "Could not read a card within 25 seconds."), timeoutFacts, timeoutHint))
    }
    step.activity.reader.execute {
        while (!stop.get() && SystemClock.elapsedRealtime() < deadline - 1500) {
            try {
                val facts = read()
                step.post { step.result(ok(done, facts)) }
                return@execute
            } catch (e: NoCard) {
            } catch (e: ReaderException) {
                if (e.reason !in retryable) return@execute step.post { step.result(readerFailure(step, e)) }
            } catch (e: IOException) {
                // SDK가 응답 값을 거부한 경우("Invalid ...")만 다시 묻고, 연결 실패는 바로 알린다.
                if (e.message?.startsWith("Invalid") != true) return@execute step.post { step.result(readerFailure(step, e)) }
            } catch (e: InterruptedException) {
                return@execute
            }
            try { Thread.sleep(300) } catch (e: InterruptedException) { return@execute }
        }
    }
}

private val again = { ko: String, en: String ->
    tr("$ko 다시 해 보려면 다시 시도를 눌러요.", "$en To try again, tap Try again.")
}

private fun waited() = tr("기다린 시간", "Waited") to tr("25초", "25 s")

/** IC: 카드 응답(ATR)을 받으면 성공. ATR 길이만 보여 준다. */
private fun ic(step: Step) = card(step,
    tr("IC 카드를 칩이 있는 쪽부터 리더에 끝까지 꽂아 주세요.", "Insert an IC card chip first, all the way into the reader."),
    tr("25초 안에 카드 응답(ATR)을 받으면 성공이에요.", "Passes if the card answers (ATR) within 25 seconds."),
    tr("IC 리더에 이상이 없어요.", "The IC reader works."),
    listOf(tr("카드 응답", "Card answer") to tr("없음", "None"), waited()),
    again("카드를 끝까지 꽂은 채로 기다려 보세요.", "Keep the card fully inserted and wait.")) {
    val length = hardware.readAtrLength()
    listOf(tr("ATR 길이", "ATR length") to tr("${length}바이트", "$length bytes"))
}

/** MSR: 트랙을 하나 이상 읽으면 성공. 트랙 번호와 길이만 보여 준다. */
private fun msr(step: Step) = card(step,
    tr("카드의 마그네틱 띠가 리더 쪽을 향하게 해서 한 번에 긁어 주세요.", "Face the magnetic stripe toward the reader and swipe the card in one go."),
    tr("25초 안에 트랙을 하나 이상 읽으면 성공이에요.", "Passes if at least one track is read within 25 seconds."),
    tr("마그네틱 리더에 이상이 없어요.", "The magnetic stripe reader works."),
    listOf(tr("읽은 트랙", "Tracks read") to tr("없음", "None"), waited()),
    again("카드를 멈추지 말고 일정한 빠르기로 긁어 보세요.", "Swipe at a steady speed without stopping.")) {
    val t = hardware.readTrackLengths()
    val lengths = listOf(t.track1, t.track2, t.track3)
    if (lengths.all { it == 0 }) throw NoCard()
    val read = lengths.withIndex().filter { it.value > 0 }.joinToString(", ") { "${it.index + 1}" }
    listOf(tr("읽은 트랙", "Tracks read") to tr("${read}번", read), tr("트랙 길이", "Track lengths") to lengths.joinToString(" / "))
}

/** RF: 카드 종류(A, B, 분류 안 됨)를 알아내면 성공. */
private fun rf(step: Step) = card(step,
    tr("카드를 리더의 비접촉 자리에 대고 잠시 기다려 주세요.", "Hold a card on the reader's contactless area and wait a moment."),
    tr("25초 안에 카드 종류를 알아내면 성공이에요.", "Passes if the card type is found within 25 seconds."),
    tr("비접촉 리더에 이상이 없어요.", "The contactless reader works."),
    listOf(tr("찾은 카드", "Card found") to tr("없음", "None"), waited()),
    again("카드를 그 자리에 붙인 채 움직이지 말아 보세요.", "Keep the card still on the reader.")) {
    val type = when (hardware.detectRfType()) {
        RfType.A -> tr("A형", "Type A")
        RfType.B -> tr("B형", "Type B")
        RfType.UNCLASSIFIED -> tr("분류 안 됨", "Unclassified")
    }
    listOf(tr("카드 종류", "Card type") to type)
}

/** LED: 마그네틱과 IC 자리을 빨강, 초록, 파랑, 흰색으로 돌려 켜고 사람이 답한다. 떠나면 끈다. */
private fun led(step: Step) {
    val colors = listOf(Triple(255, 0, 0), Triple(0, 255, 0), Triple(0, 0, 255), Triple(255, 255, 255))
    val swatches = Swatches(step.activity, intArrayOf(0xFFE11D2E.toInt(), 0xFF1DB954.toInt(), 0xFF2C5BFF.toInt(), Color.WHITE)).apply {
        contentDescription = tr("빨강, 초록, 파랑, 흰색", "Red, green, blue, white")
    }
    val stop = AtomicBoolean(false)
    step.onLeave { stop.set(true) }
    step.ask(tr("카드 리더의 마그네틱과 IC 자리이 빨강, 초록, 파랑, 흰색 순서로 켜져요.",
                "The reader's stripe and chip slots light up red, green, blue and white in turn."), swatches,
        tr("네 가지 색이 모두 보였나요?", "Did you see all four colors?"),
        tr("LED 색이 제대로 보이지 않았어요", "The LED colors did not show properly"))
    step.activity.reader.execute {
        try {
            var i = 0
            while (!stop.get()) {
                val (r, g, b) = colors[i % colors.size]
                hardware.setLed(LedZone.MSR, r, g, b)
                hardware.setLed(LedZone.IC, r, g, b)
                val shown = i % colors.size
                step.post { swatches.current = shown }
                Thread.sleep(800)
                i++
            }
        } catch (e: InterruptedException) {
        } catch (e: Exception) {
            step.post { step.result(readerFailure(step, e)) }
        } finally {
            runCatching {
                hardware.setLed(LedZone.MSR, 0, 0, 0, 0)
                hardware.setLed(LedZone.IC, 0, 0, 0, 0)
            }
        }
    }
}

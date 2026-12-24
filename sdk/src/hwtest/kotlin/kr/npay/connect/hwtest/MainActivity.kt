package kr.npay.connect.hwtest

import android.Manifest
import android.app.Activity
import android.app.AlertDialog
import android.content.Context
import android.content.pm.PackageManager
import android.content.res.Configuration
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.view.ViewGroup.LayoutParams.MATCH_PARENT
import android.view.ViewGroup.LayoutParams.WRAP_CONTENT
import android.view.WindowInsets
import android.view.WindowInsetsController
import android.widget.FrameLayout
import android.widget.LinearLayout
import android.widget.ScrollView
import android.widget.TextView
import android.window.OnBackInvokedDispatcher
import java.util.concurrent.ExecutorService
import java.util.concurrent.Executors

/** 판정은 성공, 실패, 제외 셋뿐이다. 예는 성공, 아니요는 실패, 건너뛰기는 제외. */
enum class Verdict(val key: String) { OK("ok"), FAIL("fail"), SKIP("skip") }

fun word(verdict: Verdict?): String = when (verdict) {
    Verdict.OK -> tr("성공", "Passed")
    Verdict.FAIL -> tr("실패", "Failed")
    Verdict.SKIP -> tr("제외", "Skipped")
    null -> ""
}

fun tone(verdict: Verdict?): Int = when (verdict) {
    Verdict.OK -> C.pass
    Verdict.FAIL -> C.fail
    else -> C.soft
}

/** 항목별 판정과 짧은 이유. 단말에 남아 첫 화면에서 다시 읽는다. */
object Results {
    private fun prefs(context: Context) = context.getSharedPreferences("verdicts", Context.MODE_PRIVATE)
    fun get(context: Context, id: String): Verdict? = prefs(context).getString(id, null)?.let { key ->
        Verdict.values().firstOrNull { it.key == key }
    }
    fun reason(context: Context, id: String): String = prefs(context).getString("$id.reason", null).orEmpty()
    fun set(context: Context, id: String, verdict: Verdict, reason: String) =
        prefs(context).edit().putString(id, verdict.key).putString("$id.reason", reason).apply()
    fun clear(context: Context) = prefs(context).edit().clear().apply()
}

/** 점검 항목 하나. group은 첫 화면의 묶음 이름이고, run은 Step으로 화면을 그리고 판정을 남긴다. */
class Item(val id: String, val group: String, val icon: String, val name: String, val run: (Step) -> Unit)

/** 결과 화면의 보조 글자 버튼(리더 복구, 블루투스 켜기 등). note로 버튼 아래에 한 줄을 남길 수 있다. */
class Extra(val label: String, val run: (note: (String) -> Unit) -> Unit)

/** 자동 항목의 결과. conclusion이 결과 화면의 한 줄 결론이고, 마침표를 뗀 것이 저장하는 이유다. */
class Outcome(
    val verdict: Verdict,
    val conclusion: String,
    val facts: List<Pair<String, String>> = emptyList(),
    val hint: String = "",
    val extra: Extra? = null,
)

/**
 * 항목 하나를 점검하는 동안의 화면과 수명. 항목을 떠나면(다음, 뒤로, 다시 시도) alive가 false가 되고
 * onLeave로 맡긴 정리(센서 해제, 카메라 닫기, 검색 중단 등)가 돈다. 늦게 온 작업 결과는 버려진다.
 *
 * 모든 항목의 화면은 세 부분이다: 할 일을 적은 글, 지금 일어나는 일을 보여 주는 무대(카드), 버튼.
 * 세로 화면은 위에서 아래로, 가로 화면은 왼쪽에 글과 버튼, 오른쪽에 무대를 둔다.
 */
class Step(val activity: MainActivity, val item: Item, private val queue: List<Item>, private val pos: Int) {
    var alive = true
        private set
    /** 결과가 정해졌는지. 자동 항목의 결과는 처음 것 하나만 받는다(시간 초과와 늦은 응답이 겹칠 때). */
    var settled = false
        private set
    private val cleanups = mutableListOf<() -> Unit>()
    private val main get() = activity.main

    fun onLeave(block: () -> Unit) { cleanups += block }

    fun leave() {
        if (!alive) return
        alive = false
        cleanups.asReversed().forEach { runCatching(it) }
        cleanups.clear()
    }

    fun post(block: () -> Unit) { main.post { if (alive) block() } }
    fun later(ms: Long, block: () -> Unit) { main.postDelayed({ if (alive) block() }, ms) }

    /** 작업 스레드에서 task를 돌리고 결과를 화면 스레드로 넘긴다. */
    fun <T> io(task: () -> T, then: (Result<T>) -> Unit) {
        activity.pool.execute { val r = runCatching(task); post { then(r) } }
    }

    fun granted(vararg permissions: String) = permissions.all {
        activity.checkSelfPermission(it) == PackageManager.PERMISSION_GRANTED
    }

    private val ctx: Context get() = activity

    // ---- 화면 조각 ----

    /** 위 막대: 뒤로, 전체에서 지금 어디인지 보이는 띠, 오른쪽 글자 버튼. 한 항목만 점검하면 띠가 없다. */
    private fun bar(right: String, onRight: () -> Unit): View = LinearLayout(ctx).apply {
        gravity = Gravity.CENTER_VERTICAL
        setPadding(ctx.dp(8), 0, ctx.dp(12), 0)
        addView(FrameLayout(ctx).apply {
            addView(IconView(ctx, "back", C.text, 2f), FrameLayout.LayoutParams(ctx.dp(24), ctx.dp(24), Gravity.CENTER))
            background = ripple(null, oval(-1))
            contentDescription = tr("뒤로", "Back")
            isClickable = true
            isFocusable = true
            setOnClickListener { activity.leaveRun() }
        }, LinearLayout.LayoutParams(ctx.dp(48), ctx.dp(48)))
        val middle = if (queue.size == 1) View(ctx) else Band(ctx, queue, queue.map { if (it == item && !settled) null else Results.get(ctx, it.id) }, if (settled) -1 else pos).apply {
            contentDescription = tr("${queue.size}개 중 ${pos + 1}번째", "Item ${pos + 1} of ${queue.size}")
        }
        addView(middle, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { marginStart = ctx.dp(8); marginEnd = ctx.dp(12) })
        addView(ctx.link(right) { onRight() })
    }

    /** words와 below는 글, stage는 무대에 놓을 것, buttons는 아래 버튼. fill이면 무대를 여백 없이 채운다(카메라). */
    private fun page(right: String, onRight: () -> Unit, words: List<View>, stage: View, below: List<View>, vararg buttons: View) {
        val wide = activity.wide
        val card = FrameLayout(ctx).apply {
            background = shape(C.card, ctx.dpf(24))
            clipToOutline = true
            addView(stage, stage.layoutParams as? FrameLayout.LayoutParams ?: FrameLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT, Gravity.CENTER))
        }
        val foot = LinearLayout(ctx).apply { buttons.forEachIndexed { i, b ->
            addView(b, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { if (i > 0) marginStart = ctx.dp(12) })
        } }
        fun column(views: List<View>, gap: Int) = LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL
            views.forEachIndexed { i, v -> addView(v, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { if (i > 0) topMargin = ctx.dp(gap) }) }
        }
        val title = ctx.text(item.name, 32f, 700, lineHeight = 1.2f).apply { isAccessibilityHeading = true }
        val body = LinearLayout(ctx).apply {
            setPadding(ctx.dp(24), ctx.dp(8), ctx.dp(24), ctx.dp(20))
            if (wide) {
                addView(LinearLayout(ctx).apply {
                    orientation = LinearLayout.VERTICAL
                    addView(ScrollView(ctx).apply { addView(column(listOf(title) + words + below, 12)) }, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
                    addView(foot, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = ctx.dp(16) })
                }, LinearLayout.LayoutParams(0, MATCH_PARENT, 5f))
                addView(card, LinearLayout.LayoutParams(0, MATCH_PARENT, 6f).apply { marginStart = ctx.dp(28) })
            } else {
                orientation = LinearLayout.VERTICAL
                addView(column(listOf(title) + words, 12))
                addView(card, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f).apply { topMargin = ctx.dp(24) })
                if (below.isNotEmpty()) addView(column(below, 8), LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = ctx.dp(20) })
                addView(foot, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = ctx.dp(20) })
            }
        }
        activity.show(LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL
            addView(bar(right, onRight), LinearLayout.LayoutParams(MATCH_PARENT, ctx.dp(64)))
            addView(body, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
        }) { activity.leaveRun() }
    }

    private fun words(value: String, color: Int = C.soft) = ctx.text(value, 18f, 400, color, 1.4f)

    // ---- 항목 화면 ----

    /** 자동 항목이 도는 중. 오른쪽 위 "중지"는 이 항목을 제외로 남긴다. */
    fun running(status: String) = page(tr("중지", "Stop"), { skip(tr("점검을 중지했어요", "Stopped")) },
        listOf(words(status)), Ring(ctx, item.icon), emptyList())

    /** 사용자를 기다리는 자동 항목(카드): 안내, 남은 초 고리, 판정 기준. 시간이 다 되면 onTimeout. */
    fun waiting(text: String, seconds: Int, criteria: String, onTimeout: () -> Unit) {
        val ring = Ring(ctx, item.icon, seconds)
        page(tr("건너뛰기", "Skip"), { skip(tr("건너뛰었어요", "Skipped")) }, listOf(words(text, C.text), words(criteria)), ring, emptyList())
        fun tick() {
            if (settled) return
            if (ring.remaining <= 0) onTimeout() else later(1000) { ring.remaining -= 1; tick() }
        }
        tick()
    }

    /** 사람이 보고 답하는 항목: 안내, 무대의 실시간 화면(없으면 아이콘), 질문, 아니요(실패) / 예(성공). 건너뛰기는 제외. */
    fun ask(text: String, live: View?, question: String, noReason: String, extra: View? = null) {
        val stage = extra ?: live ?: IconView(ctx, item.icon)
        page(tr("건너뛰기", "Skip"), { skip(tr("건너뛰었어요", "Skipped")) }, listOf(words(text)), stage,
            listOf(ctx.text(question, 20f, 600, lineHeight = 1.35f)),
            ctx.pill(tr("아니요", "No"), false) { answer(Verdict.FAIL, noReason) },
            ctx.pill(tr("예", "Yes"), true) { answer(Verdict.OK, "") })
    }

    /** 결과 화면. 판정을 저장하고, 오른쪽 위 "다시 시도", 아래 "다음"을 둔다. 처음 한 번만 받는다. */
    fun result(outcome: Outcome) {
        if (settled || !alive) return
        settled = true
        Results.set(activity, item.id, outcome.verdict, if (outcome.verdict == Verdict.OK) "" else outcome.conclusion.removeSuffix("."))
        activity.keep { showResult(outcome) }
    }

    private fun showResult(outcome: Outcome) {
        val stage = LinearLayout(ctx).apply {
            orientation = LinearLayout.VERTICAL
            gravity = Gravity.CENTER_HORIZONTAL
            layoutParams = FrameLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT, Gravity.CENTER)
            setPadding(ctx.dp(28), ctx.dp(20), ctx.dp(28), ctx.dp(20))
            addView(FrameLayout(ctx).apply {
                val (mark, fill) = when (outcome.verdict) {
                    Verdict.OK -> "check" to C.passSoft
                    Verdict.FAIL -> "x" to C.failSoft
                    Verdict.SKIP -> "dash" to C.track
                }
                background = oval(fill)
                addView(IconView(ctx, mark, if (outcome.verdict == Verdict.SKIP) C.text else tone(outcome.verdict), 2f),
                    FrameLayout.LayoutParams(ctx.dp(52), ctx.dp(52), Gravity.CENTER))
            }, LinearLayout.LayoutParams(ctx.dp(96), ctx.dp(96)))
            addView(ctx.text(word(outcome.verdict), 22f, 700, if (outcome.verdict == Verdict.SKIP) C.text else tone(outcome.verdict)),
                LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { topMargin = ctx.dp(14) })
            outcome.facts.forEachIndexed { i, (label, value) ->
                addView(LinearLayout(ctx).apply {
                    addView(ctx.text(label, 16f, 400, C.soft))
                    addView(ctx.text(value, 16f, 600).apply { gravity = Gravity.END },
                        LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { marginStart = ctx.dp(16) })
                }, LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = ctx.dp(if (i == 0) 28 else 12) })
            }
        }
        val below = mutableListOf<View>()
        if (outcome.hint.isNotEmpty()) below += words(outcome.hint)
        outcome.extra?.let { extra ->
            val note = words("").apply { visibility = View.GONE }
            below += LinearLayout(ctx).apply {
                orientation = LinearLayout.VERTICAL
                addView(ctx.link(extra.label) { extra.run { text -> post { note.text = text; note.visibility = View.VISIBLE } } }.apply {
                    setPadding(0, 0, ctx.dp(12), 0)
                }, LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT))
                addView(note)
            }
        }
        page(tr("다시 시도", "Try again"), { activity.retry() }, listOf(words(outcome.conclusion, C.text)), stage, below,
            ctx.pill(if (pos == queue.lastIndex) tr("완료", "Done") else tr("다음", "Next"), true) { activity.next() })
    }

    /** 결과 화면 없이 판정을 남기고 다음 항목으로 간다(예·아니요, 건너뛰기, 터치 완료). */
    fun answer(verdict: Verdict, reason: String) {
        if (!alive) return
        settled = true
        Results.set(activity, item.id, verdict, reason)
        activity.next()
    }

    fun skip(reason: String) = answer(Verdict.SKIP, reason)

    /** 화면 전체를 쓰는 점검(화면, 터치). 시스템 바를 숨기고, 뒤로 가기는 onBack이 받는다. */
    fun fullScreen(view: View, onBack: () -> Unit) = activity.show(view, full = true, back = onBack)
}

/** 첫 화면과 항목 점검을 한 액티비티에서 바꿔 가며 보여 준다. 점검이 끝나면 결과가 채워진 첫 화면으로 돌아온다. */
class MainActivity : Activity() {
    val main = Handler(Looper.getMainLooper())
    val pool: ExecutorService = Executors.newCachedThreadPool()
    /** 리더 서비스는 한 번에 한 요청만 받으므로 리더 호출은 이 스레드 하나로 줄 세운다. */
    val reader: ExecutorService = Executors.newSingleThreadExecutor()
    /** 옆으로 나눠 놓을 만큼 넓은지. 설정 옆에 나란히 띄운 좁은 창은 세로로 놓는다. */
    val wide get() = resources.configuration.run { screenWidthDp >= 720 && screenWidthDp > screenHeightDp }

    private lateinit var root: FrameLayout
    private lateinit var items: List<Item>
    private var back: () -> Unit = { finish() }
    private var full = false
    private var wasWide = false
    /** 화면을 돌리면 다시 그릴 것. 도는 중인 항목이면 null이고, 그때는 항목을 처음부터 다시 한다. */
    private var redraw: (() -> Unit)? = null

    private var queue: List<Item> = emptyList()
    private var pos = 0
    private var step: Step? = null
    private var resumeStep = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(begin(cameraItems(this)))
        // targetSdk 35는 화면 끝까지 그리므로 시스템 바만큼 띄운다.
        root.setOnApplyWindowInsetsListener { view, insets ->
            val bars = insets.getInsets(WindowInsets.Type.systemBars() or WindowInsets.Type.displayCutout())
            if (full) view.setPadding(0, 0, 0, 0) else view.setPadding(bars.left, bars.top, bars.right, bars.bottom)
            insets
        }
        val light = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS or WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS
        window.insetsController?.setSystemBarsAppearance(if (C.dark) 0 else light, light)
        onBackInvokedDispatcher.registerOnBackInvokedCallback(OnBackInvokedDispatcher.PRIORITY_DEFAULT) { back() }
        val missing = PERMISSIONS.filter { checkSelfPermission(it) != PackageManager.PERMISSION_GRANTED }
        if (missing.isNotEmpty()) requestPermissions(missing.toTypedArray(), 1)
        showHome()
    }

    /** 색과 항목을 정하고 화면을 담을 틀을 만든다. */
    fun begin(cameras: List<Item>): View {
        C = Tokens(resources.configuration.isNightModeActive)
        items = buildItems(cameras)
        wasWide = wide
        root = FrameLayout(this).apply { setBackgroundColor(C.page) }
        return root
    }

    override fun onConfigurationChanged(newConfig: Configuration) {
        super.onConfigurationChanged(newConfig)
        if (wide == wasWide) return
        wasWide = wide
        redraw?.invoke() ?: open()
    }

    override fun onStop() {
        // 다른 앱으로 나가면 진행 중인 항목을 멈추고, 돌아오면 그 항목을 처음부터 다시 점검한다.
        val s = step
        if (s != null && !s.settled) {
            s.leave()
            resumeStep = true
        }
        super.onStop()
    }

    override fun onRestart() {
        super.onRestart()
        if (resumeStep) {
            resumeStep = false
            open()
        }
    }

    override fun onDestroy() {
        step?.leave()
        pool.shutdownNow()
        reader.shutdownNow()
        super.onDestroy()
    }

    /** 화면 하나를 띄운다. full이면 시스템 바를 숨기고 끝까지 쓴다. */
    fun show(view: View, full: Boolean = false, back: () -> Unit) {
        root.removeAllViews()
        root.addView(view, FrameLayout.LayoutParams(MATCH_PARENT, MATCH_PARENT))
        this.back = back
        if (full == this.full) return
        this.full = full
        window.insetsController?.let {
            if (full) {
                it.systemBarsBehavior = WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
                it.hide(WindowInsets.Type.systemBars())
            } else {
                it.show(WindowInsets.Type.systemBars())
            }
        }
        root.requestApplyInsets()
    }

    /** 화면을 돌려도 그대로 남아야 하는 화면을 그린다. */
    fun keep(draw: () -> Unit) {
        redraw = draw
        draw()
    }

    // ---- 점검 순서 ----

    private fun run(list: List<Item>) {
        queue = list
        pos = 0
        open()
    }

    private fun open() {
        step?.leave()
        redraw = null
        val s = Step(this, queue[pos], queue, pos)
        step = s
        s.item.run(s)
    }

    fun retry() = open()

    fun next() {
        if (++pos < queue.size) open() else leaveRun()
    }

    fun leaveRun() {
        step?.leave()
        step = null
        showHome()
    }

    // ---- 첫 화면 ----

    fun showHome() = keep {
        val verdicts = items.map { Results.get(this, it.id) }
        val failed = items.filterIndexed { i, _ -> verdicts[i] == Verdict.FAIL }
        val left = items.filterIndexed { i, _ -> verdicts[i] == null }
        val fresh = left.size == items.size
        val all = { primary: Boolean -> pill(if (fresh) tr("점검 시작", "Start test") else tr("처음부터 점검", "Test everything again"), primary) { run(items) } }
        val buttons = when {
            fresh -> listOf(all(true))
            left.isNotEmpty() -> listOf(all(false), pill(tr("이어서 점검", "Continue test"), true) { run(left) })
            failed.isNotEmpty() -> listOf(all(false), pill(tr("실패한 항목 다시 점검", "Retry failed items"), true) { run(failed) })
            else -> listOf(all(false))
        }
        val head = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            addView(text(tr("하드웨어 점검", "Hardware test"), 16f, 600, C.soft))
            addView(text(headline(verdicts), 32f, 700, lineHeight = 1.2f).apply { isAccessibilityHeading = true }, under(10))
            addView(text(detail(verdicts), 16f, 400, C.soft, 1.4f), under(8))
            addView(Band(context, items, verdicts), under(20))
        }
        val foot = LinearLayout(this).apply {
            orientation = if (wide) LinearLayout.VERTICAL else LinearLayout.HORIZONTAL
            (if (wide) buttons.reversed() else buttons).forEachIndexed { i, b ->
                addView(b, if (wide) under(if (i > 0) 12 else 0)
                           else LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { if (i > 0) marginStart = dp(12) })
            }
        }
        val list = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            items.groupBy { it.group }.entries.forEachIndexed { i, (name, members) ->
                addView(text(name, 14f, 600, C.soft).apply { isAccessibilityHeading = true }, under(if (i > 0) 24 else 0).apply { marginStart = dp(20) })
                addView(card(members), under(8))
            }
            if (!fresh) addView(link(tr("결과 지우기", "Clear results"), C.soft) { confirmClear() },
                LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { topMargin = dp(12); marginStart = dp(8) })
        }
        val page = LinearLayout(this)
        if (wide) {
            page.addView(LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                setPadding(dp(32), dp(32), 0, dp(24))
                addView(ScrollView(context).apply { addView(head) }, LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
                addView(foot, under(16))
            }, LinearLayout.LayoutParams(0, MATCH_PARENT, 5f))
            page.addView(scroll(list, 32), LinearLayout.LayoutParams(0, MATCH_PARENT, 6f))
        } else {
            page.orientation = LinearLayout.VERTICAL
            val whole = LinearLayout(this).apply {
                orientation = LinearLayout.VERTICAL
                addView(head)
                addView(list, under(28))
            }
            page.addView(scroll(whole, 24), LinearLayout.LayoutParams(MATCH_PARENT, 0, 1f))
            page.addView(foot.apply { setPadding(dp(24), dp(12), dp(24), dp(20)) })
        }
        show(page) { finish() }
    }

    private fun under(top: Int) = LinearLayout.LayoutParams(MATCH_PARENT, WRAP_CONTENT).apply { topMargin = dp(top) }

    private fun scroll(content: View, side: Int) = ScrollView(this).apply {
        setPadding(dp(side), dp(32), dp(side), dp(24))
        clipToPadding = false
        scrollBarStyle = View.SCROLLBARS_OUTSIDE_OVERLAY
        addView(content)
    }

    private fun headline(verdicts: List<Verdict?>): String {
        val failed = verdicts.count { it == Verdict.FAIL }
        val left = verdicts.count { it == null }
        return when {
            left == verdicts.size -> tr("이 단말이 제대로\n작동하는지 확인해요", "Check that this\ndevice works")
            failed > 0 -> tr("${failed}개 항목이\n실패했어요", if (failed == 1) "1 item failed" else "$failed items failed")
            left > 0 -> tr("${left}개 항목이\n남았어요", if (left == 1) "1 item left" else "$left items left")
            else -> tr("이상이 없어요", "Everything works")
        }
    }

    private fun detail(verdicts: List<Verdict?>): String {
        fun count(verdict: Verdict?) = verdicts.count { it == verdict }
        if (count(null) == verdicts.size) return tr("${verdicts.size}개 항목을 차례로 점검해요. 카드 리더를 확인할 IC·마그네틱·비접촉 카드를 준비해 주세요.",
            "Goes through ${verdicts.size} items. Have a chip, magnetic stripe and contactless card ready for the card reader.")
        val parts = mutableListOf(tr("${verdicts.size}개 중 ${count(Verdict.OK)}개 성공", "${count(Verdict.OK)} of ${verdicts.size} passed"))
        if (count(Verdict.FAIL) > 0 && count(null) > 0) parts += tr("${count(null)}개 남음", "${count(null)} left")
        if (count(Verdict.SKIP) > 0) parts += tr("${count(Verdict.SKIP)}개 제외", "${count(Verdict.SKIP)} skipped")
        return parts.joinToString(", ")
    }

    private fun confirmClear() {
        AlertDialog.Builder(this)
            .setTitle(tr("결과를 지울까요?", "Clear results?"))
            .setMessage(tr("단말에 남은 점검 결과를 모두 지워요.", "Clears all test results saved on this device."))
            .setPositiveButton(tr("지우기", "Clear")) { _, _ -> Results.clear(this); showHome() }
            .setNegativeButton(tr("취소", "Cancel"), null)
            .show()
    }

    /** 한 묶음의 카드. 줄을 누르면 그 항목만 점검한다. */
    private fun card(members: List<Item>) = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL
        background = shape(C.card, dpf(24))
        clipToOutline = true
        members.forEachIndexed { i, item ->
            if (i > 0) addView(View(context).apply { setBackgroundColor(C.page) },
                LinearLayout.LayoutParams(MATCH_PARENT, dp(1)).apply { marginStart = dp(64); marginEnd = dp(20) })
            addView(row(item))
        }
    }

    private fun row(item: Item): View {
        val verdict = Results.get(this, item.id)
        val why = if (verdict == null || verdict == Verdict.OK) "" else Results.reason(this, item.id)
        return LinearLayout(this).apply {
            gravity = Gravity.CENTER_VERTICAL
            minimumHeight = dp(60)
            setPadding(dp(20), dp(10), dp(20), dp(10))
            addView(IconView(context, item.icon), LinearLayout.LayoutParams(dp(26), dp(26)))
            addView(LinearLayout(context).apply {
                orientation = LinearLayout.VERTICAL
                addView(text(item.name, 17f))
                if (why.isNotEmpty()) addView(text(why, 14f, 400, C.soft), under(2))
            }, LinearLayout.LayoutParams(0, WRAP_CONTENT, 1f).apply { marginStart = dp(18) })
            addView(text(word(verdict), 15f, 600, tone(verdict)), LinearLayout.LayoutParams(WRAP_CONTENT, WRAP_CONTENT).apply { marginStart = dp(12) })
            background = ripple(null, shape(-1, 0f))
            isClickable = true
            isFocusable = true
            contentDescription = listOf(item.name, word(verdict), why).filter { it.isNotEmpty() }.joinToString(", ")
            setOnClickListener { run(listOf(item)) }
        }
    }

    companion object {
        /** 점검에 쓰는 실행 중 권한. ROM은 pm install -g로 미리 주지만, 따로 깐 APK는 처음에 묻는다. */
        val PERMISSIONS = listOf(Manifest.permission.RECORD_AUDIO, Manifest.permission.CAMERA,
            Manifest.permission.BLUETOOTH_SCAN, Manifest.permission.BLUETOOTH_CONNECT,
            Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.NEARBY_WIFI_DEVICES)
    }
}

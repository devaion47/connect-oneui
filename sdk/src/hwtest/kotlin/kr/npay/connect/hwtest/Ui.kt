package kr.npay.connect.hwtest

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Canvas
import android.graphics.Paint
import android.graphics.Path
import android.graphics.RectF
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.graphics.text.LineBreakConfig
import android.graphics.drawable.RippleDrawable
import android.provider.Settings
import android.view.Gravity
import android.view.View
import android.widget.TextView
import java.util.Locale
import kotlin.math.abs
import kotlin.math.atan2
import kotlin.math.max
import kotlin.math.min
import kotlin.math.sqrt

/** 기기 언어가 한국어면 ko, 아니면 en. */
fun tr(ko: String, en: String): String = if (Locale.getDefault().language == "ko") ko else en

/** 색. 이 단말의 LED 조명, 소프트웨어 업데이트 화면과 같은 계열이다. 누를 것은 accent, 판정은 pass와 fail만 색을 쓴다. */
class Tokens(val dark: Boolean) {
    private fun pick(light: Long, night: Long) = (if (dark) night else light).toInt()
    val page = pick(0xFFF3F4F6, 0xFF050607)
    val card = pick(0xFFFFFFFF, 0xFF17191D)
    val text = pick(0xFF16181C, 0xFFF1F3F6)
    val soft = pick(0xFF5E646E, 0xFFA2A9B4)
    val track = pick(0xFFD9DEE7, 0xFF343942)
    val accent = pick(0xFF2466D8, 0xFF7FA9FF)
    val onAccent = pick(0xFFFFFFFF, 0xFF0B1220)
    val pass = pick(0xFF1B7F4B, 0xFF6FD39B)
    val passSoft = pick(0xFFE1F3E9, 0xFF16301F)
    val fail = pick(0xFFB3261E, 0xFFFF9A90)
    val failSoft = pick(0xFFFBE7E5, 0xFF3B1D1A)
}

/** 지금 쓰는 토큰. MainActivity.begin이 밤 모드에 맞게 바꾼다. */
var C = Tokens(false)

fun Context.dp(value: Number): Int = (value.toFloat() * resources.displayMetrics.density + 0.5f).toInt()
fun Context.dpf(value: Number): Float = value.toFloat() * resources.displayMetrics.density

fun face(weight: Int): Typeface = Typeface.create(Typeface.DEFAULT, weight, false)

fun shape(color: Int, radius: Float, stroke: Int = 0, strokeColor: Int = 0) = GradientDrawable().apply {
    setColor(color)
    cornerRadius = radius
    if (stroke > 0) setStroke(stroke, strokeColor)
}

fun oval(color: Int) = GradientDrawable().apply {
    shape = GradientDrawable.OVAL
    setColor(color)
}

/** 누르면 물결이 퍼지는 배경. */
fun ripple(content: android.graphics.drawable.Drawable?, mask: android.graphics.drawable.Drawable? = null) =
    RippleDrawable(ColorStateList.valueOf(if (C.dark) 0x22FFFFFF else 0x16000000), content, mask)

/** 글자 크기는 sp, 줄 간격은 배수. 숫자는 고정폭(tabular)으로 흔들리지 않게 한다. */
fun Context.text(value: CharSequence, size: Float, weight: Int = 400, color: Int = C.text, lineHeight: Float = 1.3f) =
    TextView(this).apply {
        text = value
        textSize = size
        typeface = face(weight)
        setTextColor(color)
        setLineSpacing(0f, lineHeight)
        fontFeatureSettings = "tnum"
        includeFontPadding = false
        setLineBreakWordStyle(LineBreakConfig.LINE_BREAK_WORD_STYLE_PHRASE)  // 한국어를 낱말 가운데에서 나누지 않는다
    }

/** 52dp 버튼. 주 버튼은 accent 면, 보조 버튼은 트랙색 면. */
fun Context.pill(label: String, primary: Boolean, onClick: () -> Unit): TextView = text(label, 17f, 600,
    if (primary) C.onAccent else C.text).apply {
    gravity = Gravity.CENTER
    minHeight = dp(52)
    setPadding(dp(16), dp(8), dp(16), dp(8))
    background = ripple(shape(if (primary) C.accent else C.track, dpf(26)))
    isClickable = true
    isFocusable = true
    setOnClickListener { onClick() }
}

/** 글자 버튼(중지, 건너뛰기, 다시 시도). 높이 48dp. */
fun Context.link(label: String, color: Int = C.accent, onClick: () -> Unit): TextView = text(label, 16f, 600, color).apply {
    gravity = Gravity.CENTER
    minHeight = dp(48)
    setPadding(dp(12), 0, dp(12), 0)
    background = ripple(null, shape(-1, dpf(24)))
    isClickable = true
    isFocusable = true
    setOnClickListener { onClick() }
}

/**
 * 24 그리드 선 아이콘. SVG path를 Canvas에 그린다.
 * 지원하는 명령은 M L H V C A Z(소문자 포함), 도형은 rect와 circle.
 */
object Icons {
    private val sources = mapOf(
        "back" to listOf("M15 5l-7 7 7 7"),
        "chev" to listOf("M9 5l7 7-7 7"),
        "check" to listOf("M5 12.5l4.5 4.5L19 7.5"),
        "x" to listOf("M6 6l12 12M18 6L6 18"),
        "dash" to listOf("M6 12h12"),
        "audio" to listOf("M4 9.5h3.5L12 6v12l-4.5-3.5H4z", "M15.5 9.5a3.5 3.5 0 010 5M18 7a7 7 0 010 10"),
        "bt" to listOf("M7 7.5l10 9-5 4.5V3l5 4.5-10 9"),
        "wifi" to listOf("M3 9.5a13 13 0 0118 0M6 12.8a8.5 8.5 0 0112 0M9 16a4 4 0 016 0", "circle 12 19 .8"),
        "acc" to listOf("M12 20V6M12 6l-3 3M12 6l3 3M4 20h16M4 20l3-3"),
        "light" to listOf("circle 12 12 3.8",
            "M12 3v2.2M12 18.8V21M3 12h2.2M18.8 12H21M5.6 5.6l1.6 1.6M16.8 16.8l1.6 1.6M5.6 18.4l1.6-1.6M16.8 7.2l1.6-1.6"),
        "camera" to listOf("M4 8h3.5l1.8-2.5h5.4L16.5 8H20v11H4z", "circle 12 13 3.4"),
        "screen" to listOf("rect 6 3 12 18 2", "M6 17h12"),
        "touch" to listOf("M10 11V5.5a1.5 1.5 0 013 0V11",
            "M13 10.5a1.5 1.5 0 013 0v1a1.5 1.5 0 013 0V15a6 6 0 01-6 6h-1a6 6 0 01-5-2.7l-2.6-4a1.5 1.5 0 012.4-1.8L10 15"),
        "module" to listOf("rect 6.5 6.5 11 11 1.5",
            "M9.5 3v3.5M14.5 3v3.5M9.5 17.5V21M14.5 17.5V21M3 9.5h3.5M3 14.5h3.5M17.5 9.5H21M17.5 14.5H21"),
        "ic" to listOf("rect 3 6 18 12 2", "rect 6 9.5 4.5 4 .8"),
        "msr" to listOf("rect 3 6 18 12 2", "M3 9.5h18", "M6 14.5h5"),
        "rf" to listOf("rect 3 7 12 9 1.5", "M17.5 8.5a4 4 0 010 6M20 6.5a7 7 0 010 10"),
        "led" to listOf("M9 18h6M10 21h4",
            "M12 3a6 6 0 00-3.5 10.9c.6.5 1 1.2 1 2V16h5v-.1c0-.8.4-1.5 1-2A6 6 0 0012 3z"),
    )
    private val cache = HashMap<String, Path>()

    fun path(name: String): Path = cache.getOrPut(name) {
        Path().also { p -> sources.getValue(name).forEach { shapeInto(p, it) } }
    }

    private fun shapeInto(p: Path, src: String) {
        val parts = src.split(' ')
        when (parts[0]) {
            "circle" -> p.addCircle(parts[1].toFloat(), parts[2].toFloat(), parts[3].toFloat(), Path.Direction.CW)
            "rect" -> {
                val (x, y, w, h, r) = parts.drop(1).map { it.toFloat() }
                p.addRoundRect(RectF(x, y, x + w, y + h), r, r, Path.Direction.CW)
            }
            else -> SvgPath(src).into(p)
        }
    }

    /** SVG path 문자열 해석기. 호(A)는 중심 표기로 바꿔 Path.arcTo로 그린다(회전 없는 호만 쓴다). */
    private class SvgPath(val s: String) {
        var i = 0
        var x = 0f
        var y = 0f
        var sx = 0f
        var sy = 0f

        fun skip() { while (i < s.length && (s[i] == ' ' || s[i] == ',')) i++ }
        fun hasNumber(): Boolean { skip(); return i < s.length && (s[i].isDigit() || s[i] == '-' || s[i] == '.' || s[i] == '+') }
        fun number(): Float {
            skip()
            val start = i
            if (s[i] == '-' || s[i] == '+') i++
            var dot = false
            while (i < s.length && (s[i].isDigit() || (s[i] == '.' && !dot))) { if (s[i] == '.') dot = true; i++ }
            return s.substring(start, i).toFloat()
        }
        fun flag(): Boolean { skip(); return s[i++] == '1' }

        fun into(p: Path) {
            var cmd = 'M'
            while (true) {
                skip()
                if (i >= s.length) return
                if (s[i].isLetter()) cmd = s[i++]
                val rel = cmd.isLowerCase()
                val ox = if (rel) x else 0f
                val oy = if (rel) y else 0f
                when (cmd.uppercaseChar()) {
                    'M' -> {
                        x = ox + number(); y = oy + number(); sx = x; sy = y
                        p.moveTo(x, y)
                        cmd = if (rel) 'l' else 'L'  // 이어지는 좌표쌍은 선
                    }
                    'L' -> { x = ox + number(); y = oy + number(); p.lineTo(x, y) }
                    'H' -> { x = ox + number(); p.lineTo(x, y) }
                    'V' -> { y = oy + number(); p.lineTo(x, y) }
                    'C' -> {
                        val x1 = ox + number(); val y1 = oy + number()
                        val x2 = ox + number(); val y2 = oy + number()
                        x = ox + number(); y = oy + number()
                        p.cubicTo(x1, y1, x2, y2, x, y)
                    }
                    'A' -> {
                        val rx = number(); val ry = number(); number()
                        val large = flag(); val sweep = flag()
                        val ex = ox + number(); val ey = oy + number()
                        arc(p, rx, ry, large, sweep, ex, ey)
                        x = ex; y = ey
                    }
                    'Z' -> { p.close(); x = sx; y = sy }
                    else -> throw IllegalArgumentException("svg $cmd")
                }
                if (cmd.uppercaseChar() == 'Z' && hasNumber()) cmd = 'L'
            }
        }

        /** SVG 끝점 표기 호를 중심 표기로 바꾼다(SVG 1.1 부록 F.6.5, 회전 0). */
        fun arc(p: Path, rx0: Float, ry0: Float, large: Boolean, sweep: Boolean, ex: Float, ey: Float) {
            var rx = abs(rx0)
            var ry = abs(ry0)
            val hx = (x - ex) / 2
            val hy = (y - ey) / 2
            val lambda = hx * hx / (rx * rx) + hy * hy / (ry * ry)
            if (lambda > 1) { rx *= sqrt(lambda); ry *= sqrt(lambda) }
            val num = rx * rx * ry * ry - rx * rx * hy * hy - ry * ry * hx * hx
            val den = rx * rx * hy * hy + ry * ry * hx * hx
            val coef = (if (large == sweep) -1 else 1) * sqrt(max(0f, num / den))
            val cxp = coef * rx * hy / ry
            val cyp = -coef * ry * hx / rx
            val cx = cxp + (x + ex) / 2
            val cy = cyp + (y + ey) / 2
            fun angle(ux: Float, uy: Float) = Math.toDegrees(atan2(uy.toDouble(), ux.toDouble())).toFloat()
            val start = angle((hx - cxp) / rx, (hy - cyp) / ry)
            var delta = angle((-hx - cxp) / rx, (-hy - cyp) / ry) - start
            if (!sweep && delta > 0) delta -= 360f
            if (sweep && delta < 0) delta += 360f
            p.arcTo(RectF(cx - rx, cy - ry, cx + rx, cy + ry), start, delta, false)
        }
    }
}

/** 선 아이콘 하나. weight는 24 그리드 단위의 선 굵기라 크기에 따라 함께 커진다. */
class IconView(context: Context, name: String, var color: Int = C.text, private val weight: Float = 1.7f) : View(context) {
    var name: String = name
        set(value) { field = value; invalidate() }
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        style = Paint.Style.STROKE
        strokeCap = Paint.Cap.ROUND
        strokeJoin = Paint.Join.ROUND
    }

    override fun onDraw(canvas: Canvas) {
        val side = min(width, height) / 24f
        canvas.save()
        canvas.translate((width - side * 24) / 2, (height - side * 24) / 2)
        canvas.scale(side, side)
        paint.color = color
        paint.strokeWidth = weight
        canvas.drawPath(Icons.path(name), paint)
        canvas.restore()
    }
}

/**
 * 점검 전체를 한눈에 보는 띠. 항목마다 한 칸이고 묶음 사이는 더 벌어진다. 칸은 판정의 색으로 차고, 지금 하는 항목은 accent다.
 * 색만으로 가르지 않게, 성공은 꽉 찬 칸, 실패는 두 배로 높은 칸, 제외는 속이 빈 칸으로 그린다.
 */
class Band(context: Context, private val items: List<Item>, private val verdicts: List<Verdict?>, private val current: Int = -1) : View(context) {
    private val paint = Paint(Paint.ANTI_ALIAS_FLAG)
    private val box = RectF()

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) =
        setMeasuredDimension(MeasureSpec.getSize(widthMeasureSpec), context.dp(16))

    override fun onDraw(canvas: Canvas) {
        val d = context.dpf(1)
        val breaks = (1 until items.size).count { items[it].group != items[it - 1].group }
        val cell = (width - (items.size - 1) * 3 * d - breaks * 7 * d) / items.size
        var x = 0f
        items.forEachIndexed { i, item ->
            if (i > 0) x += if (item.group != items[i - 1].group) 10 * d else 3 * d
            val verdict = verdicts[i]
            val half = (if (verdict == Verdict.FAIL && i != current) 8 else 4) * d
            val line = if (verdict == Verdict.SKIP && i != current) 1.5f * d else 0f
            paint.style = if (line > 0) Paint.Style.STROKE else Paint.Style.FILL
            paint.strokeWidth = line
            paint.color = if (i == current) C.accent else if (verdict == null) C.track else tone(verdict)
            box.set(x + line / 2, height / 2f - half + line / 2, x + cell - line / 2, height / 2f + half - line / 2)
            val r = min(box.height() / 2, 4 * d)
            canvas.drawRoundRect(box, r, r, paint)
            x += cell
        }
    }
}

/** 무대 가운데의 고리. 자동 항목이 도는 동안은 아이콘 둘레를 돌고, 카드를 기다릴 때는 남은 초와 함께 줄어든다. */
class Ring(context: Context, private val icon: String, private val total: Int = 0) : View(context) {
    var remaining: Int = total
        set(value) { field = value; invalidate(); contentDescription = tr("${value}초 남음", "$value seconds left") }
    private val still = Settings.Global.getFloat(context.contentResolver, Settings.Global.ANIMATOR_DURATION_SCALE, 1f) == 0f
    private val ring = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE; strokeCap = Paint.Cap.ROUND; strokeJoin = Paint.Join.ROUND }
    private val digits = Paint(Paint.ANTI_ALIAS_FLAG).apply {
        textAlign = Paint.Align.CENTER
        typeface = face(600)
        fontFeatureSettings = "tnum"
    }
    private val oval = RectF()

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) = setMeasuredDimension(context.dp(168), context.dp(168))

    override fun onDraw(canvas: Canvas) {
        val w = context.dpf(8)
        ring.strokeWidth = w
        oval.set(w / 2, w / 2, width - w / 2, height - w / 2)
        ring.color = C.track
        canvas.drawOval(oval, ring)
        ring.color = C.accent
        if (total > 0) {
            if (remaining > 0) canvas.drawArc(oval, -90f, 360f * remaining / total, false, ring)
            digits.color = C.text
            digits.textSize = context.dpf(56)
            canvas.drawText("$remaining", width / 2f, height / 2f - (digits.descent() + digits.ascent()) / 2, digits)
            return
        }
        canvas.drawArc(oval, if (still) -90f else (System.currentTimeMillis() % 1200L) * .3f - 90, 90f, false, ring)
        val side = context.dpf(64) / 24
        canvas.save()
        canvas.translate((width - side * 24) / 2, (height - side * 24) / 2)
        canvas.scale(side, side)
        ring.color = C.text
        ring.strokeWidth = 1.4f
        canvas.drawPath(Icons.path(icon), ring)
        canvas.restore()
        if (!still) postInvalidateOnAnimation()
    }
}

/** LED 항목의 색 견본(56dp 원). 지금 켜진 색은 테두리를 띄워 두른다. */
class Swatches(context: Context, private val colors: IntArray) : View(context) {
    var current = -1
        set(value) { field = value; invalidate() }
    private val fill = Paint(Paint.ANTI_ALIAS_FLAG)
    private val edge = Paint(Paint.ANTI_ALIAS_FLAG).apply { style = Paint.Style.STROKE }

    override fun onMeasure(widthMeasureSpec: Int, heightMeasureSpec: Int) = setMeasuredDimension(context.dp(colors.size * 80), context.dp(80))

    override fun onDraw(canvas: Canvas) {
        val d = context.dpf(1)
        colors.forEachIndexed { i, color ->
            val cx = (40 + i * 80) * d
            val cy = 40 * d
            fill.color = color
            canvas.drawCircle(cx, cy, 28 * d, fill)
            edge.color = C.track
            edge.strokeWidth = d
            canvas.drawCircle(cx, cy, 27.5f * d, edge)
            if (i == current) {
                edge.color = C.text
                edge.strokeWidth = 3 * d
                canvas.drawCircle(cx, cy, 34.5f * d, edge)
            }
        }
    }
}

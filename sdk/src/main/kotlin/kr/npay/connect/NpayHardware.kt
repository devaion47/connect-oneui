package kr.npay.connect

import android.net.LocalSocket
import android.net.LocalSocketAddress
import java.io.DataInputStream
import java.io.IOException

enum class RfType { A, B, UNCLASSIFIED }
enum class LedZone { MSR, IC }
data class TrackLengths(val track1: Int, val track2: Int, val track3: Int)
enum class Failure { IO, FRAME, IDENTITY, RECOVERY, TIMEOUT, INVALID_REQUEST, BUSY }

class ReaderException(val reason: Failure) : IOException(reason.name)

/** Reader firmware per card network (VAN), in the order of the service's model codes 1..5. */
val MODELS = listOf("NC1-KIS", "NC1-KIC", "NC1-NIC", "NC1-SMT", "NC1-AOP")

/** Synchronous API. Call from an IO worker in an authorized ROM client. */
class NpayHardware internal constructor(private val exchange: (ByteArray) -> ByteArray) {
    constructor() : this({ request ->
        LocalSocket().use { socket ->
            socket.connect(LocalSocketAddress("npay-reader", LocalSocketAddress.Namespace.RESERVED))
            socket.soTimeout = 25_000
            socket.outputStream.write(request)
            ByteArray(5).also { DataInputStream(socket.inputStream).readFully(it) }
        }
    })

    private fun call(op: Int, r: Int = 0, g: Int = 0, b: Int = 0): List<Int> {
        val reply = exchange(byteArrayOf(1, op.toByte(), r.toByte(), g.toByte(), b.toByte()))
        if (reply.size != 5 || reply[0].toInt() != 1) throw IOException("Invalid reader reply")
        val status = reply[1].toInt() and 255
        if (status != 0) {
            val reason = Failure.values().getOrNull(status - 1) ?: throw IOException("Unknown reader status")
            throw ReaderException(reason)
        }
        return (2..4).map { reply[it].toInt() and 255 }
    }

    /**
     * Verifies a fresh production-mode response and returns its model and firmware build, e.g. "NC1-KIC 0012".
     * The two-character version prefix before the build differs by card network (KIS "P1", KICC "XR") and is not returned.
     */
    fun verifyModule(): String {
        val (model, high, low) = call(1)
        val name = MODELS.getOrNull(model - 1) ?: throw IOException("Unknown reader model")
        return "%s %04d".format(name, high * 256 + low)
    }

    fun detectRfType(): RfType = when (call(2)[0]) {
        1 -> RfType.A
        2 -> RfType.B
        4 -> RfType.UNCLASSIFIED
        else -> throw IOException("Invalid RF type")
    }

    fun readAtrLength(): Int = call(3)[0].also {
        if (it !in 2..33) throw IOException("Invalid ATR length")
    }

    fun readTrackLengths(): TrackLengths {
        val (a, b, c) = call(4)
        return TrackLengths(a, b, c)
    }

    /** All values are 0..255. Brightness zero turns this zone off. */
    fun setLed(zone: LedZone, red: Int, green: Int, blue: Int, brightness: Int = 255) {
        require(listOf(red, green, blue, brightness).all { it in 0..255 })
        fun scale(v: Int) = (v * brightness + 127) / 255
        call(if (zone == LedZone.MSR) 5 else 6, scale(red), scale(green), scale(blue))
    }

    /** Clears an interrupted diagnostic only after a fresh production identity check. */
    fun verifyRecovery() { call(7) }
}

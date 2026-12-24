package kr.npay.connect

fun main() {
    var reply = byteArrayOf(1, 0, 2, 0, 0)
    var request = emptyList<Int>()
    val hw = NpayHardware { bytes ->
        request = bytes.map { it.toInt() and 255 }
        reply
    }
    check(hw.detectRfType() == RfType.B && request == listOf(1, 2, 0, 0, 0))
    reply = byteArrayOf(1, 0, 0, 37, 104)
    check(hw.readTrackLengths() == TrackLengths(0, 37, 104))
    hw.setLed(LedZone.IC, 255, 64, 0, 128)
    check(request == listOf(1, 6, 128, 32, 0))
    check(runCatching { hw.setLed(LedZone.MSR, -1, 0, 0) }.isFailure)
    reply = byteArrayOf(1, 0, 1, 0, 10)
    check(hw.verifyModule() == "NC1-KIS 0010" && request == listOf(1, 1, 0, 0, 0))
    reply = byteArrayOf(1, 0, 2, 4, 210.toByte())
    check(hw.verifyModule() == "NC1-KIC 1234")
    reply = byteArrayOf(1, 0, 9, 0, 1)
    check(runCatching { hw.verifyModule() }.isFailure)
    reply = byteArrayOf(1, 4, 0, 0, 0)
    check((runCatching { hw.verifyModule() }.exceptionOrNull() as ReaderException).reason == Failure.RECOVERY)
    reply = byteArrayOf(0)
    check(runCatching { hw.readAtrLength() }.isFailure)
}

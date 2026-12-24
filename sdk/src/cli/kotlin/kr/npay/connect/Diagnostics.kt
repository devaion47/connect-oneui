package kr.npay.connect

import kotlin.system.exitProcess

/** Entry point for 'adb shell npay-hw'. Prints diagnostic summaries only. */
fun main(args: Array<String>) {
    val hw = NpayHardware()
    try {
        val result = when (args.toList()) {
            listOf("identity") -> hw.verifyModule()
            listOf("rf") -> hw.detectRfType().name
            listOf("ic") -> "ATR length ${hw.readAtrLength()}"
            listOf("msr") -> hw.readTrackLengths().toString()
            listOf("recover") -> { hw.verifyRecovery(); "Production identity verified" }
            else -> {
                require(args.size in 5..6 && args[0] == "led") {
                    "identity | rf | ic | msr | recover | led MSR|IC R G B [brightness]"
                }
                hw.setLed(LedZone.valueOf(args[1]), args[2].toInt(), args[3].toInt(),
                    args[4].toInt(), args.getOrNull(5)?.toInt() ?: 255)
                "LED request completed"
            }
        }
        println(result)
    } catch (e: Exception) {
        System.err.println(e.message)
        exitProcess(1)
    }
}

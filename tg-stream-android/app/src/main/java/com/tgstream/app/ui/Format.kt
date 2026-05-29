package com.tgstream.app.ui

import kotlin.math.roundToLong

object Format {
    fun size(bytes: Long): String {
        if (bytes <= 0) return "?"
        val units = listOf("B", "KB", "MB", "GB", "TB")
        var value = bytes.toDouble()
        var i = 0
        while (value >= 1024 && i < units.size - 1) {
            value /= 1024
            i++
        }
        return if (value >= 10) "${value.roundToLong()} ${units[i]}" else "%.1f %s".format(value, units[i])
    }

    fun duration(seconds: Double?): String {
        val s = (seconds ?: 0.0).roundToLong()
        if (s <= 0) return ""
        val h = s / 3600
        val m = (s % 3600) / 60
        val sec = s % 60
        return if (h > 0) "%d:%02d:%02d".format(h, m, sec) else "%d:%02d".format(m, sec)
    }

    fun typeIcon(type: String): String = when (type.uppercase()) {
        "PRIVATE" -> "\uD83D\uDC64"
        "BOT" -> "\uD83E\uDD16"
        "GROUP", "SUPERGROUP" -> "\uD83D\uDC65"
        "CHANNEL" -> "\uD83D\uDCE3"
        else -> "\uD83D\uDCAC"
    }
}

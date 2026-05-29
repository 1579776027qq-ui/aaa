package com.tgstream.app.data

import android.content.Context
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Persists the backend base URL (e.g. http://192.168.1.10:8766) in SharedPreferences
 * and exposes it as an observable flow.
 */
class SettingsStore private constructor(context: Context) {
    private val prefs = context.applicationContext.getSharedPreferences("tg_stream", Context.MODE_PRIVATE)

    private val _baseUrl = MutableStateFlow(prefs.getString(KEY_BASE_URL, "").orEmpty())
    val baseUrl: StateFlow<String> = _baseUrl.asStateFlow()

    fun setBaseUrl(raw: String) {
        val normalized = normalize(raw)
        prefs.edit().putString(KEY_BASE_URL, normalized).apply()
        _baseUrl.value = normalized
    }

    companion object {
        private const val KEY_BASE_URL = "base_url"

        @Volatile
        private var instance: SettingsStore? = null

        fun get(context: Context): SettingsStore =
            instance ?: synchronized(this) {
                instance ?: SettingsStore(context).also { instance = it }
            }

        /** Add a scheme if missing and guarantee exactly one trailing slash. */
        fun normalize(raw: String): String {
            var url = raw.trim()
            if (url.isEmpty()) return ""
            if (!url.startsWith("http://") && !url.startsWith("https://")) {
                url = "http://$url"
            }
            if (!url.endsWith("/")) url = "$url/"
            return url
        }
    }
}

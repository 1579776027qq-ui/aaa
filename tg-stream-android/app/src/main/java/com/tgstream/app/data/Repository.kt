package com.tgstream.app.data

import kotlinx.serialization.json.Json
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import retrofit2.Retrofit
import retrofit2.converter.kotlinx.serialization.asConverterFactory
import java.util.concurrent.TimeUnit

/**
 * Builds (and caches) a Retrofit-backed [ApiService] for the current base URL.
 * When the base URL changes the cached client is rebuilt automatically.
 */
class Repository(private val settings: SettingsStore) {

    private val json = Json {
        ignoreUnknownKeys = true
        coerceInputValues = true
    }

    private val httpClient: OkHttpClient = OkHttpClient.Builder()
        .connectTimeout(15, TimeUnit.SECONDS)
        .readTimeout(60, TimeUnit.SECONDS)
        .build()

    private var cachedUrl: String = ""
    private var cachedService: ApiService? = null

    val baseUrl: String get() = settings.baseUrl.value

    private fun service(): ApiService {
        val url = settings.baseUrl.value
        require(url.isNotEmpty()) { "未设置服务器地址" }
        val current = cachedService
        if (current != null && url == cachedUrl) return current
        val retrofit = Retrofit.Builder()
            .baseUrl(url)
            .client(httpClient)
            .addConverterFactory(json.asConverterFactory("application/json".toMediaType()))
            .build()
        return retrofit.create(ApiService::class.java).also {
            cachedService = it
            cachedUrl = url
        }
    }

    suspend fun me(): Me = service().me()

    suspend fun chats(limit: Int = 200): List<Chat> = service().chats(limit)

    suspend fun videos(chatId: Long, limit: Int = 40, offset: Int = 0): List<Video> =
        service().videos(chatId, limit, offset)

    /** Build an absolute URL from a backend-relative path like "/thumb/1/2". */
    fun absoluteUrl(path: String): String {
        val base = settings.baseUrl.value.trimEnd('/')
        if (path.startsWith("http://") || path.startsWith("https://")) return path
        val p = if (path.startsWith("/")) path else "/$path"
        return "$base$p"
    }

    fun streamUrl(chatId: Long, msgId: Long): String = absoluteUrl("/stream/$chatId/$msgId")
}

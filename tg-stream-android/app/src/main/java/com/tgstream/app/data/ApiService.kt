package com.tgstream.app.data

import retrofit2.http.GET
import retrofit2.http.Path
import retrofit2.http.Query

interface ApiService {
    @GET("api/me")
    suspend fun me(): Me

    @GET("api/chats")
    suspend fun chats(@Query("limit") limit: Int = 200): List<Chat>

    @GET("api/chat/{chatId}/videos")
    suspend fun videos(
        @Path("chatId") chatId: Long,
        @Query("limit") limit: Int = 40,
        @Query("offset") offset: Int = 0,
    ): List<Video>
}

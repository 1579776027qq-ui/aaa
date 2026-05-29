package com.tgstream.app.data

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable

@Serializable
data class Me(
    val id: Long,
    @SerialName("first_name") val firstName: String? = null,
    @SerialName("last_name") val lastName: String? = null,
    val username: String? = null,
    @SerialName("is_premium") val isPremium: Boolean = false,
    @SerialName("dc_id") val dcId: Int? = null,
) {
    val displayName: String
        get() = listOfNotNull(firstName, lastName).joinToString(" ").ifBlank { username ?: id.toString() }
}

@Serializable
data class Chat(
    val id: Long,
    val type: String = "",
    val title: String = "",
    val username: String? = null,
    val unread: Int = 0,
)

@Serializable
data class Video(
    val id: Long,
    val date: String? = null,
    val caption: String = "",
    val size: Long = 0,
    val duration: Double? = null,
    val name: String = "",
    val mime: String = "video/mp4",
    val thumb: String = "",
)

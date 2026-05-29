package com.tgstream.app.ui.screens

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.remember
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.viewinterop.AndroidView
import androidx.media3.common.MediaItem
import androidx.media3.common.util.UnstableApi
import androidx.media3.exoplayer.ExoPlayer
import androidx.media3.ui.PlayerView
import com.tgstream.app.TgStreamApp

@OptIn(UnstableApi::class)
@Composable
fun PlayerScreen(
    chatId: Long,
    msgId: Long,
    name: String,
    onBack: () -> Unit,
) {
    val context = LocalContext.current
    val app = context.applicationContext as TgStreamApp
    val streamUrl = remember(chatId, msgId) { app.repository.streamUrl(chatId, msgId) }

    val player = remember {
        ExoPlayer.Builder(context).build().apply {
            setMediaItem(MediaItem.fromUri(streamUrl))
            playWhenReady = true
            prepare()
        }
    }

    DisposableEffect(Unit) {
        onDispose { player.release() }
    }

    Box(modifier = Modifier.fillMaxSize()) {
        AndroidView(
            modifier = Modifier.fillMaxSize(),
            factory = { ctx ->
                PlayerView(ctx).apply {
                    this.player = player
                    useController = true
                    setBackgroundColor(Color.Black.value.toInt())
                    setShowNextButton(false)
                    setShowPreviousButton(false)
                }
            },
        )
    }
}

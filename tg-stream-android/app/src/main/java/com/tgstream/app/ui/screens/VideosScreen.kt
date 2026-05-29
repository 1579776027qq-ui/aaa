package com.tgstream.app.ui.screens

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.itemsIndexed
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.collectAsState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.viewmodel.compose.viewModel
import coil.compose.AsyncImage
import coil.request.ImageRequest
import com.tgstream.app.TgStreamApp
import com.tgstream.app.data.Video
import com.tgstream.app.ui.Format
import com.tgstream.app.ui.UiState
import com.tgstream.app.ui.VideosViewModel

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun VideosScreen(
    chatId: Long,
    title: String,
    onVideoClick: (Video) -> Unit,
    onBack: () -> Unit,
) {
    val vm: VideosViewModel = viewModel(factory = VideosViewModel.factory(chatId))
    val state by vm.state.collectAsState()
    val loadingMore by vm.loadingMore.collectAsState()
    val hasMore by vm.hasMore.collectAsState()
    val app = LocalContext.current.applicationContext as TgStreamApp
    val listState = rememberLazyListState()

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text(title.ifBlank { "视频" }, maxLines = 1, overflow = TextOverflow.Ellipsis) },
                navigationIcon = {
                    IconButton(onClick = onBack) {
                        Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回")
                    }
                },
            )
        },
    ) { padding ->
        Box(modifier = Modifier.fillMaxSize().padding(padding)) {
            when (val s = state) {
                is UiState.Loading -> Center { CircularProgressIndicator() }
                is UiState.Error -> Center {
                    Column(horizontalAlignment = Alignment.CenterHorizontally) {
                        Text(s.message, color = MaterialTheme.colorScheme.error)
                        Text(
                            "点此重试",
                            color = MaterialTheme.colorScheme.primary,
                            modifier = Modifier.padding(top = 12.dp).clickable { vm.load() },
                        )
                    }
                }
                is UiState.Success -> {
                    if (s.data.isEmpty()) {
                        Center { Text("这个聊天里没找到视频", color = MaterialTheme.colorScheme.onSurface) }
                    } else {
                        // Trigger load-more when nearing the end of the list.
                        LaunchedEffect(listState, s.data.size, hasMore) {
                            snapshotLastVisible(listState) { last ->
                                if (hasMore && last >= s.data.size - 4) vm.loadMore()
                            }
                        }
                        LazyColumn(state = listState, modifier = Modifier.fillMaxSize()) {
                            itemsIndexed(s.data, key = { _, v -> v.id }) { _, video ->
                                VideoRow(
                                    video = video,
                                    thumbUrl = app.repository.absoluteUrl(video.thumb),
                                    onClick = { onVideoClick(video) },
                                )
                            }
                            if (loadingMore) {
                                item {
                                    Box(
                                        modifier = Modifier.fillMaxWidth().padding(16.dp),
                                        contentAlignment = Alignment.Center,
                                    ) { CircularProgressIndicator(strokeWidth = 2.dp) }
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun VideoRow(video: Video, thumbUrl: String, onClick: () -> Unit) {
    Row(
        modifier = Modifier
            .fillMaxWidth()
            .clickable(onClick = onClick)
            .padding(12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Box(
            modifier = Modifier
                .width(120.dp)
                .aspectRatio(16f / 9f)
                .clip(RoundedCornerShape(8.dp))
                .background(Color(0xFF0A0F16)),
            contentAlignment = Alignment.Center,
        ) {
            AsyncImage(
                model = ImageRequest.Builder(LocalContext.current).data(thumbUrl).crossfade(true).build(),
                contentDescription = video.name,
                contentScale = ContentScale.Crop,
                modifier = Modifier.fillMaxSize(),
            )
            video.duration?.let {
                Box(
                    modifier = Modifier
                        .align(Alignment.BottomEnd)
                        .padding(4.dp)
                        .clip(RoundedCornerShape(4.dp))
                        .background(Color(0xCC000000))
                        .padding(horizontal = 4.dp, vertical = 1.dp),
                ) {
                    Text(Format.duration(it), color = Color.White, style = MaterialTheme.typography.labelSmall)
                }
            }
        }
        Column(modifier = Modifier.padding(start = 12.dp).fillMaxWidth()) {
            Text(
                video.name.ifBlank { "video" },
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurface,
                maxLines = 2,
                overflow = TextOverflow.Ellipsis,
            )
            val sub = buildString {
                append(Format.size(video.size))
                video.date?.let { if (it.length >= 10) append(" · ${it.substring(0, 10)}") }
            }
            Text(
                sub,
                style = MaterialTheme.typography.bodySmall,
                color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.6f),
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (video.caption.isNotBlank()) {
                Text(
                    video.caption,
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.5f),
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
    }
}

@Composable
private fun Center(content: @Composable () -> Unit) {
    Box(modifier = Modifier.fillMaxSize(), contentAlignment = Alignment.Center) { content() }
}

private suspend fun snapshotLastVisible(
    listState: androidx.compose.foundation.lazy.LazyListState,
    onChange: (Int) -> Unit,
) {
    androidx.compose.runtime.snapshotFlow {
        listState.layoutInfo.visibleItemsInfo.lastOrNull()?.index ?: 0
    }.collect { onChange(it) }
}

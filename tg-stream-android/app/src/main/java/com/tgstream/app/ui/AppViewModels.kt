package com.tgstream.app.ui

import androidx.lifecycle.ViewModel
import androidx.lifecycle.ViewModelProvider
import androidx.lifecycle.viewModelScope
import androidx.lifecycle.viewmodel.CreationExtras
import androidx.lifecycle.viewmodel.initializer
import androidx.lifecycle.viewmodel.viewModelFactory
import androidx.lifecycle.ViewModelProvider.AndroidViewModelFactory.Companion.APPLICATION_KEY
import com.tgstream.app.TgStreamApp
import com.tgstream.app.data.Chat
import com.tgstream.app.data.Me
import com.tgstream.app.data.Repository
import com.tgstream.app.data.Video
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

private fun errorText(e: Throwable): String = when (e) {
    is java.net.UnknownHostException -> "找不到服务器，请检查地址"
    is java.net.ConnectException -> "无法连接服务器，请确认后端已启动且在同一网络"
    is java.net.SocketTimeoutException -> "连接超时"
    is IllegalArgumentException -> e.message ?: "地址无效"
    else -> e.message ?: e.javaClass.simpleName
}

class ChatsViewModel(private val repo: Repository) : ViewModel() {
    private val _me = MutableStateFlow<Me?>(null)
    val me: StateFlow<Me?> = _me.asStateFlow()

    private val _state = MutableStateFlow<UiState<List<Chat>>>(UiState.Loading)
    val state: StateFlow<UiState<List<Chat>>> = _state.asStateFlow()

    init {
        load()
    }

    fun load() {
        _state.value = UiState.Loading
        viewModelScope.launch {
            try {
                _me.value = runCatching { repo.me() }.getOrNull()
                _state.value = UiState.Success(repo.chats())
            } catch (e: Throwable) {
                _state.value = UiState.Error(errorText(e))
            }
        }
    }

    companion object {
        val Factory: ViewModelProvider.Factory = viewModelFactory {
            initializer { ChatsViewModel(app(this).repository) }
        }
    }
}

class VideosViewModel(private val repo: Repository, private val chatId: Long) : ViewModel() {
    private val _state = MutableStateFlow<UiState<List<Video>>>(UiState.Loading)
    val state: StateFlow<UiState<List<Video>>> = _state.asStateFlow()

    private val _loadingMore = MutableStateFlow(false)
    val loadingMore: StateFlow<Boolean> = _loadingMore.asStateFlow()

    private val _hasMore = MutableStateFlow(true)
    val hasMore: StateFlow<Boolean> = _hasMore.asStateFlow()

    private val pageSize = 40
    private val items = mutableListOf<Video>()

    init {
        load()
    }

    fun load() {
        _state.value = UiState.Loading
        items.clear()
        _hasMore.value = true
        viewModelScope.launch {
            try {
                val page = repo.videos(chatId, pageSize, 0)
                items.addAll(page)
                _hasMore.value = page.size >= pageSize
                _state.value = UiState.Success(items.toList())
            } catch (e: Throwable) {
                _state.value = UiState.Error(errorText(e))
            }
        }
    }

    fun loadMore() {
        if (_loadingMore.value || !_hasMore.value) return
        if (_state.value !is UiState.Success) return
        _loadingMore.value = true
        viewModelScope.launch {
            try {
                val page = repo.videos(chatId, pageSize, items.size)
                items.addAll(page)
                _hasMore.value = page.size >= pageSize
                _state.value = UiState.Success(items.toList())
            } catch (_: Throwable) {
                // keep existing list; ignore pagination errors silently
            } finally {
                _loadingMore.value = false
            }
        }
    }

    companion object {
        fun factory(chatId: Long): ViewModelProvider.Factory = viewModelFactory {
            initializer { VideosViewModel(app(this).repository, chatId) }
        }
    }
}

private fun app(extras: CreationExtras): TgStreamApp =
    extras[APPLICATION_KEY] as TgStreamApp

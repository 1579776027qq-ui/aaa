package com.tgstream.app

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.ui.Modifier
import androidx.navigation.NavType
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import androidx.navigation.compose.rememberNavController
import androidx.navigation.navArgument
import com.tgstream.app.ui.screens.ChatsScreen
import com.tgstream.app.ui.screens.PlayerScreen
import com.tgstream.app.ui.screens.SettingsScreen
import com.tgstream.app.ui.screens.VideosScreen
import com.tgstream.app.ui.theme.TgStreamTheme

class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)

        val app = application as TgStreamApp
        val startDestination = if (app.settings.baseUrl.value.isEmpty()) "settings" else "chats"

        setContent {
            TgStreamTheme {
                Surface(
                    modifier = Modifier.fillMaxSize(),
                    color = MaterialTheme.colorScheme.background,
                ) {
                    val nav = rememberNavController()
                    NavHost(navController = nav, startDestination = startDestination) {
                        composable("settings") {
                            SettingsScreen(
                                onSaved = {
                                    nav.navigate("chats") {
                                        popUpTo("settings") { inclusive = true }
                                    }
                                },
                                canGoBack = app.settings.baseUrl.value.isNotEmpty(),
                                onBack = { nav.popBackStack() },
                            )
                        }
                        composable("chats") {
                            ChatsScreen(
                                onChatClick = { chat ->
                                    val title = java.net.URLEncoder.encode(chat.title, "UTF-8")
                                    nav.navigate("videos/${chat.id}?title=$title")
                                },
                                onSettings = { nav.navigate("settings") },
                            )
                        }
                        composable(
                            route = "videos/{chatId}?title={title}",
                            arguments = listOf(
                                navArgument("chatId") { type = NavType.LongType },
                                navArgument("title") { defaultValue = "" },
                            ),
                        ) { entry ->
                            val chatId = entry.arguments?.getLong("chatId") ?: 0L
                            val title = java.net.URLDecoder.decode(
                                entry.arguments?.getString("title") ?: "", "UTF-8",
                            )
                            VideosScreen(
                                chatId = chatId,
                                title = title,
                                onVideoClick = { video ->
                                    val name = java.net.URLEncoder.encode(video.name, "UTF-8")
                                    nav.navigate("player/$chatId/${video.id}?name=$name")
                                },
                                onBack = { nav.popBackStack() },
                            )
                        }
                        composable(
                            route = "player/{chatId}/{msgId}?name={name}",
                            arguments = listOf(
                                navArgument("chatId") { type = NavType.LongType },
                                navArgument("msgId") { type = NavType.LongType },
                                navArgument("name") { defaultValue = "" },
                            ),
                        ) { entry ->
                            val chatId = entry.arguments?.getLong("chatId") ?: 0L
                            val msgId = entry.arguments?.getLong("msgId") ?: 0L
                            val name = java.net.URLDecoder.decode(
                                entry.arguments?.getString("name") ?: "", "UTF-8",
                            )
                            PlayerScreen(
                                chatId = chatId,
                                msgId = msgId,
                                name = name,
                                onBack = { nav.popBackStack() },
                            )
                        }
                    }
                }
            }
        }
    }
}

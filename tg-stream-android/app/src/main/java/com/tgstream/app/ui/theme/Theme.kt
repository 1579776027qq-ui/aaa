package com.tgstream.app.ui.theme

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

private val TgBlue = Color(0xFF3390EC)

private val DarkColors = darkColorScheme(
    primary = TgBlue,
    onPrimary = Color.White,
    background = Color(0xFF0E1621),
    surface = Color(0xFF17212B),
    onBackground = Color(0xFFE6ECF2),
    onSurface = Color(0xFFE6ECF2),
    surfaceVariant = Color(0xFF1F2C3A),
)

private val LightColors = lightColorScheme(
    primary = TgBlue,
    onPrimary = Color.White,
)

@Composable
fun TgStreamTheme(
    darkTheme: Boolean = isSystemInDarkTheme(),
    content: @Composable () -> Unit,
) {
    MaterialTheme(
        colorScheme = if (darkTheme) DarkColors else LightColors,
        content = content,
    )
}

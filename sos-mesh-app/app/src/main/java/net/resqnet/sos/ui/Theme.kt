package net.resqnet.sos.ui

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Composable
import androidx.compose.ui.graphics.Color

val SosRed = Color(0xFFC62828)
val OkGreen = Color(0xFF2E7D32)
val WarnAmber = Color(0xFFF9A825)

private val Light = lightColorScheme(
    primary = SosRed,
    onPrimary = Color.White,
    secondary = Color(0xFF37474F),
    tertiary = OkGreen,
)

private val Dark = darkColorScheme(
    primary = Color(0xFFEF5350),
    onPrimary = Color.Black,
    secondary = Color(0xFFB0BEC5),
    tertiary = Color(0xFF81C784),
)

@Composable
fun ResQNetTheme(content: @Composable () -> Unit) {
    MaterialTheme(colorScheme = if (isSystemInDarkTheme()) Dark else Light, content = content)
}

package com.tgstream.app.ui.screens

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material3.Button
import androidx.compose.material3.CircularProgressIndicator
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.tgstream.app.TgStreamApp
import com.tgstream.app.data.Repository
import com.tgstream.app.data.SettingsStore
import kotlinx.coroutines.launch

@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun SettingsScreen(
    onSaved: () -> Unit,
    canGoBack: Boolean,
    onBack: () -> Unit,
) {
    val context = LocalContext.current
    val app = context.applicationContext as TgStreamApp
    val scope = rememberCoroutineScope()

    var input by remember { mutableStateOf(app.settings.baseUrl.value) }
    var testing by remember { mutableStateOf(false) }
    var message by remember { mutableStateOf<String?>(null) }
    var success by remember { mutableStateOf(false) }

    Scaffold(
        topBar = {
            TopAppBar(
                title = { Text("服务器设置") },
                navigationIcon = {
                    if (canGoBack) {
                        IconButton(onClick = onBack) {
                            Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "返回")
                        }
                    }
                },
            )
        },
    ) { padding ->
        Column(
            modifier = Modifier
                .fillMaxSize()
                .padding(padding)
                .padding(20.dp)
                .verticalScroll(rememberScrollState()),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            Text(
                "填写 TG Stream 后端地址（端口默认 8766）。\n例如：192.168.1.10:8766 或 http://10.0.2.2:8766",
                style = MaterialTheme.typography.bodyMedium,
                color = MaterialTheme.colorScheme.onSurface,
            )
            OutlinedTextField(
                value = input,
                onValueChange = { input = it; message = null },
                label = { Text("后端地址") },
                placeholder = { Text("http://192.168.1.10:8766") },
                singleLine = true,
                modifier = Modifier.fillMaxWidth(),
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri),
            )

            Button(
                onClick = {
                    val normalized = SettingsStore.normalize(input)
                    if (normalized.isEmpty()) {
                        message = "请输入地址"
                        success = false
                        return@Button
                    }
                    app.settings.setBaseUrl(normalized)
                    testing = true
                    message = null
                    scope.launch {
                        val result = runCatching { Repository(app.settings).me() }
                        testing = false
                        result.onSuccess {
                            success = true
                            message = "连接成功：${it.displayName}"
                            onSaved()
                        }.onFailure {
                            success = false
                            message = "保存成功，但连接测试失败：${it.message ?: it.javaClass.simpleName}。可仍然进入。"
                        }
                    }
                },
                enabled = !testing,
                modifier = Modifier.fillMaxWidth(),
            ) {
                if (testing) {
                    CircularProgressIndicator(
                        modifier = Modifier.padding(end = 8.dp),
                        strokeWidth = 2.dp,
                    )
                }
                Text("保存并连接")
            }

            OutlinedButton(
                onClick = {
                    val normalized = SettingsStore.normalize(input)
                    app.settings.setBaseUrl(normalized)
                    onSaved()
                },
                modifier = Modifier.fillMaxWidth(),
            ) {
                Text("仅保存并进入")
            }

            message?.let {
                Text(
                    it,
                    color = if (success) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.error,
                    style = MaterialTheme.typography.bodyMedium,
                )
            }
        }
    }
}

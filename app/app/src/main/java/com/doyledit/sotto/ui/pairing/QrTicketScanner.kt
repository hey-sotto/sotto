// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.pairing

import android.Manifest
import android.content.pm.PackageManager
import android.util.Log
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.Preview
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.camera.view.PreviewView
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.aspectRatio
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.viewinterop.AndroidView
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.doyledit.sotto.transport.QrTicketAnalyzer
import java.util.concurrent.Executors

private const val TAG = "SottoPairing"

/**
 * The camera half of pairing (docs/specs/transport.md section 4.1): a live preview that
 * reads the Mac's QR ticket and hands it to [onTicket].
 *
 * The camera is requested on first use and bound to this composable's lifecycle, so it
 * is released the moment the scanner leaves the screen. Decoding runs on a dedicated
 * decode thread through [QrTicketAnalyzer], which delivers exactly one ticket; the
 * callback is dispatched back through a [rememberUpdatedState] handle so a recomposition
 * between binding and scanning cannot fire a stale one.
 *
 * @param onTicket called once with the scanned ticket text, on the decode thread.
 * @param modifier layout modifier for the preview surface.
 */
@Composable
fun QrTicketScanner(
    onTicket: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val context = LocalContext.current
    var granted by remember {
        mutableStateOf(
            ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) ==
                PackageManager.PERMISSION_GRANTED,
        )
    }
    val request =
        rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { allowed ->
            granted = allowed
        }

    if (granted) {
        CameraPreview(onTicket, modifier)
    } else {
        CameraRationale(onAllow = { request.launch(Manifest.permission.CAMERA) }, modifier = modifier)
    }
}

/** The pre-grant explanation: why the camera is wanted and that nothing is recorded. */
@Composable
private fun CameraRationale(
    onAllow: () -> Unit,
    modifier: Modifier = Modifier,
) {
    Column(
        modifier = modifier.fillMaxWidth(),
        horizontalAlignment = Alignment.CenterHorizontally,
        verticalArrangement = Arrangement.spacedBy(12.dp),
    ) {
        Text(
            "Sotto needs the camera to read the code on your Mac. " +
                "Nothing is recorded; the frame is decoded on the phone.",
            style = MaterialTheme.typography.bodyMedium,
            textAlign = TextAlign.Center,
        )
        Button(onClick = onAllow) {
            Text("Allow camera")
        }
    }
}

/** The bound camera preview: frames flow through the analyzer until one holds a ticket. */
@Composable
private fun CameraPreview(
    onTicket: (String) -> Unit,
    modifier: Modifier = Modifier,
) {
    val context = LocalContext.current
    val lifecycleOwner = LocalLifecycleOwner.current
    val currentOnTicket by rememberUpdatedState(onTicket)
    val previewView = remember { PreviewView(context) }
    var unavailable by remember { mutableStateOf(false) }

    DisposableEffect(lifecycleOwner) {
        // Decoding is real work (a plane copy plus a TRY_HARDER ZXing pass per frame), so it
        // runs on its own thread; on the main executor it would stutter the preview and the
        // buttons around it.
        val decodeExecutor = Executors.newSingleThreadExecutor()
        val mainExecutor = ContextCompat.getMainExecutor(context)
        val future = ProcessCameraProvider.getInstance(context)
        var provider: ProcessCameraProvider? = null
        var disposed = false
        val analysis =
            ImageAnalysis
                .Builder()
                .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                .build()
                .apply { setAnalyzer(decodeExecutor, QrTicketAnalyzer(onTicket = { currentOnTicket(it) })) }
        // Both this listener and onDispose run on the main executor, so the guard is enough
        // to keep a provider that finishes initializing after disposal from binding a camera
        // nothing would ever unbind.
        future.addListener({
            if (!disposed) {
                val preview =
                    Preview.Builder().build().apply { surfaceProvider = previewView.surfaceProvider }
                runCatching {
                    val ready = future.get()
                    provider = ready
                    ready.unbindAll()
                    ready.bindToLifecycle(lifecycleOwner, CameraSelector.DEFAULT_BACK_CAMERA, preview, analysis)
                }.onFailure {
                    unavailable = true
                    Log.w(TAG, "camera bind failed; the code can still be pasted", it)
                }
            }
        }, mainExecutor)
        onDispose {
            disposed = true
            provider?.unbindAll()
            analysis.clearAnalyzer()
            decodeExecutor.shutdown()
        }
    }

    if (unavailable) {
        Text(
            "This phone's camera is not available. Enter the code instead.",
            style = MaterialTheme.typography.bodyMedium,
            textAlign = TextAlign.Center,
            modifier = modifier.fillMaxWidth(),
        )
        return
    }
    AndroidView(
        factory = { previewView },
        modifier =
            modifier
                .fillMaxWidth()
                .aspectRatio(1f)
                .clip(RoundedCornerShape(20.dp)),
    )
}

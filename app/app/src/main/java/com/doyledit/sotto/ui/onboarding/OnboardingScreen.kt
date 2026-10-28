// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.onboarding

import android.content.Intent
import android.provider.Settings
import androidx.activity.compose.BackHandler
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.automirrored.filled.ArrowBack
import androidx.compose.material.icons.filled.CheckCircle
import androidx.compose.material.icons.filled.GraphicEq
import androidx.compose.material.icons.filled.Link
import androidx.compose.material.icons.filled.Lock
import androidx.compose.material.icons.filled.Mic
import androidx.compose.material.icons.filled.Notifications
import androidx.compose.material.icons.filled.NotificationsActive
import androidx.compose.material.icons.filled.RecordVoiceOver
import androidx.compose.material.icons.filled.Terminal
import androidx.compose.material.icons.filled.VpnKey
import androidx.compose.material3.Button
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.LifecycleResumeEffect
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.tools.ShizukuGrantState
import com.doyledit.sotto.ui.a11y.announces
import com.doyledit.sotto.ui.a11y.sottoHeading
import com.doyledit.sotto.ui.settings.KeyBackupDialog
import com.doyledit.sotto.ui.settings.KeyBackupNotice
import com.doyledit.sotto.ui.settings.KeyBackupNoticeText
import com.doyledit.sotto.ui.settings.rememberKeyBackupFiles

/**
 * The static copy and button labels for one onboarding step.
 *
 * Arguments:
 *     icon: The badge illustration.
 *     title: The step heading.
 *     body: The explanation shown before any system prompt appears.
 *     primary: The primary button's label when the step still wants a grant.
 *     secondary: The skip label, or null on a step that asks for nothing.
 *     declined: What to say when the prompt came back without the grant, which has to name the
 *         screen that step's grant actually lives on.
 *     satisfiedNote: What the status note says once the step needs nothing more.
 */
private data class StepCopy(
    val icon: ImageVector,
    val title: String,
    val body: String,
    val primary: String,
    val secondary: String?,
    val declined: String = "Not granted. You can turn this on later in Tools & permissions.",
    val satisfiedNote: String = "Granted",
) {
    /** On a satisfied step the primary never re-prompts, so it reads as a plain continue. */
    val satisfiedPrimary: String get() = if (secondary == null) primary else "Continue"
}

/**
 * The first-run flow (issue #298): a welcome, the primed grants (microphone, the wake word,
 * notifications, the notification listener, Shizuku), the optional store-key restore (#371), and
 * guided pairing.
 *
 * Priming means explaining before the system dialog appears, so the user meets each prompt
 * already knowing what it buys them. Nothing here is mandatory: every grant step carries a
 * skip, and the closing screen says plainly that the rest can be turned on later. That is the
 * same default-deny posture as the Tools screen, applied to first run.
 *
 * Arguments:
 *     onFinished: Leave onboarding for the conversation.
 *     onPair: Open the pairing screen (the QR + SAS ceremony).
 *     onEnroll: Open wake-word enrollment for the optional "Hey Sotto" step.
 */
@Composable
fun OnboardingScreen(
    onFinished: () -> Unit,
    onPair: () -> Unit,
    onEnroll: () -> Unit,
    modifier: Modifier = Modifier,
    viewModel: OnboardingViewModel = viewModel(factory = OnboardingViewModel.factory(LocalContext.current)),
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    val context = LocalContext.current
    val keyBackupFiles = rememberKeyBackupFiles(viewModel::onKeyBackup)
    val permissionLauncher =
        rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) {
            viewModel.refresh()
        }

    // Three of the primed grants can move while this screen is backgrounded (system settings,
    // the Shizuku app, the pairing screen), so every resume re-probes rather than trusting the
    // snapshot the flow started with.
    LifecycleResumeEffect(Unit) {
        viewModel.refresh()
        onPauseOrDispose { }
    }

    // Onboarding is the graph's start destination, so the navigation back stack has nothing to
    // pop and a system back would finish the activity. Back has to mean the same thing as the
    // arrow in the header: the previous step, until there is no previous step.
    BackHandler(enabled = state.position > 0) { viewModel.onBack() }

    LaunchedEffect(viewModel) {
        viewModel.effects.collect { effect ->
            when (effect) {
                is OnboardingEffect.RequestPermission -> permissionLauncher.launch(effect.permission)
                OnboardingEffect.OpenNotificationListenerSettings ->
                    // Not every build ships the listener-settings screen (and a managed profile
                    // can disable it). Falling through to a re-probe leaves the step marked not
                    // granted with its skip live, rather than crashing the flow.
                    runCatching {
                        context.startActivity(Intent(Settings.ACTION_NOTIFICATION_LISTENER_SETTINGS))
                    }.onFailure { viewModel.refresh() }
                OnboardingEffect.OpenPairing -> onPair()
                OnboardingEffect.OpenEnrollment -> onEnroll()
                OnboardingEffect.Finished -> onFinished()
                is OnboardingEffect.KeyBackup -> keyBackupFiles.handle(effect.effect)
            }
        }
    }

    val copy = copyFor(state)
    Scaffold(modifier = modifier) { innerPadding ->
        Column(
            modifier =
                Modifier
                    .padding(innerPadding)
                    .fillMaxSize()
                    .padding(horizontal = 24.dp),
        ) {
            StepProgress(state, onBack = viewModel::onBack)
            Column(
                modifier =
                    Modifier
                        .weight(1f)
                        .fillMaxWidth()
                        .verticalScroll(rememberScrollState()),
                horizontalAlignment = Alignment.CenterHorizontally,
                verticalArrangement = Arrangement.Center,
            ) {
                StepBody(state, copy)
                RestoreProblem(state.step, state.keyBackup.notice)
            }
            StepActions(state, copy, onPrimary = viewModel::onPrimary, onSkip = viewModel::onSkip)
            Spacer(Modifier.height(24.dp))
        }
    }
    KeyBackupDialog(state.keyBackup.prompt, viewModel::onKeyBackup)
}

/**
 * A restore that worked moves straight on to pairing, so the only restore outcome left on the
 * step to report is a problem, such as a file that could not be read.
 */
@Composable
private fun RestoreProblem(
    step: OnboardingStep,
    notice: KeyBackupNotice?,
) {
    if (step != OnboardingStep.RestoreKey || notice == null || notice == KeyBackupNotice.RESTORED) return
    Spacer(Modifier.height(16.dp))
    KeyBackupNoticeText(notice)
}

@Composable
private fun StepProgress(
    state: OnboardingUiState,
    onBack: () -> Unit,
) {
    // A minimum, not a fixed height: at a large system font scale the step counter needs more
    // than 56dp and a hard height clips it.
    Row(
        modifier = Modifier.fillMaxWidth().heightIn(min = 56.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (state.position > 0) {
            IconButton(onClick = onBack) {
                Icon(Icons.AutoMirrored.Filled.ArrowBack, contentDescription = "Back")
            }
        }
        Spacer(Modifier.weight(1f))
        Text(
            "Step ${state.position + 1} of ${state.steps.size}",
            style = MaterialTheme.typography.labelMedium,
            color = MaterialTheme.colorScheme.onSurfaceVariant,
            // Announced, because arriving at a new step is the one thing that changes here and
            // the reader's focus is left on the button that advanced it.
            modifier = Modifier.announces("Step ${state.position + 1} of ${state.steps.size}"),
        )
    }
}

@Composable
private fun StepBody(
    state: OnboardingUiState,
    copy: StepCopy,
) {
    Surface(
        shape = CircleShape,
        color = MaterialTheme.colorScheme.primaryContainer,
        modifier = Modifier.size(76.dp),
    ) {
        Box(contentAlignment = Alignment.Center) {
            Icon(
                copy.icon,
                contentDescription = null,
                tint = MaterialTheme.colorScheme.onPrimaryContainer,
                modifier = Modifier.size(38.dp),
            )
        }
    }
    Spacer(Modifier.height(24.dp))
    Text(
        copy.title,
        style = MaterialTheme.typography.headlineMedium,
        color = MaterialTheme.colorScheme.onSurface,
        textAlign = TextAlign.Center,
        modifier = Modifier.sottoHeading(),
    )
    Spacer(Modifier.height(12.dp))
    Text(
        copy.body,
        style = MaterialTheme.typography.bodyLarge,
        color = MaterialTheme.colorScheme.onSurfaceVariant,
        textAlign = TextAlign.Center,
        modifier = Modifier.widthIn(max = 420.dp),
    )
    when {
        state.step.primesAGrant && state.satisfied -> {
            Spacer(Modifier.height(20.dp))
            StatusNote(Icons.Filled.CheckCircle, copy.satisfiedNote, MaterialTheme.colorScheme.secondary)
        }
        state.declined -> {
            Spacer(Modifier.height(20.dp))
            StatusNote(Icons.Filled.Lock, copy.declined, MaterialTheme.colorScheme.error)
        }
    }
}

@Composable
private fun StatusNote(
    icon: ImageVector,
    text: String,
    tint: Color,
) {
    Surface(
        shape = RoundedCornerShape(12.dp),
        color = MaterialTheme.colorScheme.surfaceContainerHigh,
        modifier = Modifier.widthIn(max = 420.dp),
    ) {
        Row(
            modifier = Modifier.padding(horizontal = 14.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(10.dp),
        ) {
            Icon(icon, contentDescription = null, tint = tint, modifier = Modifier.size(18.dp))
            Text(text, style = MaterialTheme.typography.bodyMedium, color = tint)
        }
    }
}

@Composable
private fun StepActions(
    state: OnboardingUiState,
    copy: StepCopy,
    onPrimary: () -> Unit,
    onSkip: () -> Unit,
) {
    Button(
        onClick = onPrimary,
        enabled = !state.asking,
        modifier = Modifier.fillMaxWidth(),
    ) {
        Text(if (state.satisfied) copy.satisfiedPrimary else copy.primary)
    }
    copy.secondary?.let { label ->
        TextButton(onClick = onSkip, modifier = Modifier.fillMaxWidth()) {
            Text(label, color = MaterialTheme.colorScheme.onSurfaceVariant)
        }
    }
}

// The Shizuku step is the only one whose copy depends on live state (there is no point
// offering a grant with no binder to grant it), so it is computed; the rest are constants.
private fun copyFor(state: OnboardingUiState): StepCopy =
    if (state.step == OnboardingStep.Shizuku) {
        shizukuCopy(state.grants.shizuku)
    } else {
        STEP_COPY.getValue(state.step)
    }

private val STEP_COPY: Map<OnboardingStep, StepCopy> =
    mapOf(
        OnboardingStep.Welcome to
            StepCopy(
                icon = Icons.Filled.GraphicEq,
                title = "Welcome to Sotto",
                body =
                    "A voice assistant that runs on hardware you own. Your phone listens, your " +
                        "Mac thinks, and the link between them is encrypted end to end. No third " +
                        "party ever sees your audio, your text, or what you asked for.",
                primary = "Get started",
                secondary = null,
            ),
        OnboardingStep.Microphone to
            StepCopy(
                icon = Icons.Filled.Mic,
                title = "The microphone",
                body =
                    "Speech is captured, transcribed, acted on, and discarded. Only the rolling " +
                        "text of the conversation is kept, never the audio.",
                primary = "Allow the microphone",
                secondary = "Not now",
                declined = "Not granted. Voice mode will ask again the first time you use it.",
            ),
        OnboardingStep.WakeWord to
            StepCopy(
                icon = Icons.Filled.RecordVoiceOver,
                title = "\"Hey Sotto\"",
                body =
                    "Optional. Say \"Hey Sotto\" a few times so Sotto can tune the wake word to " +
                        "your voice and this room, and (if you like) only wake for you. You can " +
                        "always set this up later from Settings.",
                primary = "Set up the wake word",
                secondary = "Skip",
                declined = "Not set up. The wake word stays off; turn it on from Settings anytime.",
            ),
        OnboardingStep.Notifications to
            StepCopy(
                icon = Icons.Filled.Notifications,
                title = "Notifications",
                body =
                    "Sotto posts one quiet ongoing notification while the link to your Mac is " +
                        "up, so you can always see when it is connected. It also tells you when " +
                        "a reply lands, when an action needs your OK, and when something went " +
                        "wrong, all only while you are elsewhere.",
                primary = "Allow notifications",
                secondary = "Not now",
                declined = "Not granted. Sotto will run silently, with nothing in your shade.",
            ),
        OnboardingStep.NotificationListener to
            StepCopy(
                icon = Icons.Filled.NotificationsActive,
                title = "Reading notifications",
                body =
                    "Optional. The notification listener is what lets you ask what you missed. " +
                        "Android grants it in system settings rather than a dialog, and the tool " +
                        "itself stays off until you switch it on in Tools & permissions.",
                primary = "Open settings",
                secondary = "Skip",
            ),
        OnboardingStep.RestoreKey to
            StepCopy(
                icon = Icons.Filled.VpnKey,
                title = "Coming from another phone?",
                body =
                    "If your Mac's store is encrypted, its key lives on your phone. Restore it " +
                        "from the backup file you saved, before pairing, so this phone unlocks " +
                        "your Mac with the right key. New to Sotto? Skip this.",
                primary = "Restore from a backup",
                secondary = "Skip",
                satisfiedNote = "This phone has a store key",
            ),
        OnboardingStep.Pairing to
            StepCopy(
                icon = Icons.Filled.Link,
                title = "Pair with your Mac",
                body =
                    "Scan the code shown by Sotto on your Mac, then check that both screens show " +
                        "the same six digits. That is what gives this phone a Mac to dial, by its " +
                        "public key and nothing else.",
                primary = "Scan the code",
                secondary = "Skip for now",
                declined = "Not paired yet. You can pair from Settings whenever your Mac is ready.",
            ),
        OnboardingStep.Done to
            StepCopy(
                icon = Icons.Filled.CheckCircle,
                title = "You are set up",
                body =
                    "Every tool is off until you switch it on. Open Tools & permissions whenever " +
                        "you want to give Sotto something new to do, and Settings to pair or " +
                        "re-pair a Mac.",
                primary = "Start talking",
                secondary = null,
            ),
    )

// Shizuku cannot be bundled or self-started: the privileged service is one the user starts
// (docs/specs/tools.md section 6.2), so with no binder running the step says so plainly and
// offers to move on rather than pointing at a button that would do nothing.
private fun shizukuCopy(grant: ShizukuGrantState): StepCopy {
    val unavailable = grant == ShizukuGrantState.Unavailable
    return StepCopy(
        icon = Icons.Filled.Terminal,
        title = "Elevated actions",
        body =
            if (unavailable) {
                "Optional, and only for the ADB-level tools such as toggling system settings. " +
                    "They need the separate Shizuku app, started by you. Nothing else in Sotto " +
                    "depends on it, so you can set it up another day."
            } else {
                "Optional, and only for the ADB-level tools such as toggling system settings. " +
                    "Shizuku is running on this phone; granting it here lets those tools work " +
                    "once you switch them on."
            },
        primary = if (unavailable) "Continue without it" else "Grant Shizuku",
        secondary = if (unavailable) null else "Skip",
        declined = "Not granted. The elevated tools stay unavailable until you grant Shizuku.",
    )
}

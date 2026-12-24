// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.conversation

import android.Manifest
import android.content.pm.PackageManager
import androidx.compose.animation.core.Animatable
import androidx.compose.animation.core.spring
import androidx.compose.foundation.gestures.detectTapGestures
import androidx.compose.foundation.gestures.scrollBy
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.BoxWithConstraints
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.consumeWindowInsets
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.LazyListState
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.lazy.rememberLazyListState
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.filled.Menu
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalNavigationDrawer
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TopAppBar
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.rememberUpdatedState
import androidx.compose.runtime.saveable.rememberSaveable
import androidx.compose.runtime.setValue
import androidx.compose.runtime.snapshotFlow
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.TransformOrigin
import androidx.compose.ui.graphics.graphicsLayer
import androidx.compose.ui.input.nestedscroll.NestedScrollConnection
import androidx.compose.ui.input.nestedscroll.NestedScrollSource
import androidx.compose.ui.input.nestedscroll.nestedScroll
import androidx.compose.ui.input.pointer.pointerInput
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.unit.Velocity
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.chat.ChatMessage
import com.doyledit.sotto.chat.ConversationIntent
import com.doyledit.sotto.chat.ConversationUiState
import com.doyledit.sotto.chat.ConversationViewModel
import com.doyledit.sotto.chat.Role
import com.doyledit.sotto.transport.LinkStatus
import com.doyledit.sotto.ui.ApplyTo
import com.doyledit.sotto.ui.ConversationHandoff
import com.doyledit.sotto.ui.a11y.SpokenText
import com.doyledit.sotto.ui.a11y.readsAs
import com.doyledit.sotto.ui.a11y.traversalGroup
import com.doyledit.sotto.ui.models.ModelPickerBadge
import com.doyledit.sotto.ui.tools.ToolConfirmationHost
import com.doyledit.sotto.voice.OnDeviceDictation
import com.doyledit.sotto.voice.OnDeviceTts
import com.doyledit.sotto.voice.OwnedDictation
import com.doyledit.sotto.voice.VoiceEngines
import com.doyledit.sotto.voice.WakeWord
import kotlinx.coroutines.launch

/**
 * Whether a wake overlay (issue #388) is currently driving the shared recognizer from its own
 * session window while this app is also foreground. The composer reads this and stands down while
 * it is set: otherwise the overlay's spoken utterance is dumped into the composer's text field and
 * its capture is cancelled mid-turn. The wake latch and in-app voice mode already defer to the same
 * [com.doyledit.sotto.voice.WakeWord.overlayActive] flag via [WakeWordHandoff].
 */
@Composable
private fun rememberOverlayActive(): Boolean {
    val context = LocalContext.current
    val overlayActive by remember(context) { WakeWord.getInstance(context).overlayActive }
        .collectAsStateWithLifecycle()
    return overlayActive
}

/**
 * The chat-and-projects workspace: a top bar carrying the drawer handle, the active
 * project, and the model badge, above the streaming transcript and composer. The
 * drawer ([ConversationDrawer]) holds the projects and the links to the other core
 * screens. The visual body lives in [ConversationContent], a pure function of state.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ConversationScreen(
    navigation: DrawerNavigation,
    handoff: ConversationHandoff,
    modifier: Modifier = Modifier,
    viewModel: ConversationViewModel =
        viewModel(factory = ConversationViewModel.transportFactory(LocalContext.current)),
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    LaunchedEffect(Unit) { viewModel.onIntent(ConversationIntent.LoadWorkspace) }
    handoff.ApplyTo(viewModel::onIntent)
    val drawer = rememberConversationDrawer(viewModel, navigation)
    val scope = rememberCoroutineScope()
    val session = rememberVoiceSession()
    val overlayActive = rememberOverlayActive()
    val voice =
        rememberVoiceControls(viewModel, session.composerDictation, active = session.active && !overlayActive)
    val enterVoiceMode = rememberMicPermissionGate(session.start)
    WakeWordHandoff(session.dictation, voiceModeActive = !session.active, onWake = enterVoiceMode)
    AssistHandoff(voiceModeActive = !session.active, onVoiceAssist = enterVoiceMode)
    val contactsPrompt = rememberPermissionPrompt(PermissionKind.CONTACTS)
    val callPrompt = rememberPermissionPrompt(PermissionKind.CALL)
    val zoom = rememberChatTextZoom()
    CompositionLocalProvider(LocalChatTextScale provides zoom.scale) {
        Box(modifier = modifier.fillMaxSize()) {
            ModalNavigationDrawer(
                drawerState = drawer.state,
                drawerContent = { ConversationDrawer(state, drawer) },
            ) {
                Scaffold(
                    topBar = {
                        ConversationTopBar(
                            title = activeChatTitle(state),
                            onOpenDrawer = { scope.launch { drawer.state.open() } },
                        )
                    },
                ) { innerPadding ->
                    ConversationContent(
                        state = state,
                        onIntent = viewModel::onIntent,
                        voice = voice,
                        onEnterVoiceMode = enterVoiceMode,
                        showConfirmationCard = session.active,
                        showActionError = !drawer.showing,
                        banner = {
                            PermissionBanner(contactsPrompt)
                            PermissionBanner(callPrompt)
                        },
                        // Pad by the scaffold insets, mark them consumed, then imePadding adds only
                        // the keyboard above them, so the composer sits flush above the keyboard
                        // without double-counting the navigation bar.
                        modifier =
                            Modifier.padding(innerPadding).consumeWindowInsets(innerPadding).pinchTextZoom(zoom.onZoom),
                    )
                }
            }
            state.notesRemoval?.let { removal -> NotesRemovalDialog(removal, viewModel::onIntent) }
            val engine = session.tts
            if (!session.active && engine != null) {
                VoiceModeScreen(
                    viewModel = viewModel,
                    dictation = session.dictation,
                    tts = engine,
                    onExit = session.exit,
                )
            }
        }
    }
}

/** The workspace top bar: the drawer handle, the active chat's title, and the model badge. */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
private fun ConversationTopBar(
    title: String,
    onOpenDrawer: () -> Unit,
) {
    TopAppBar(
        navigationIcon = {
            IconButton(onClick = onOpenDrawer) {
                Icon(Icons.Filled.Menu, contentDescription = "Open menu")
            }
        },
        title = { Text(title) },
        actions = { ModelPickerBadge() },
    )
}

/** The shared on-device voice engines and voice-mode state (see [rememberVoiceSession]). */
private class VoiceSession(
    val dictation: OnDeviceDictation,
    val composerDictation: OwnedDictation,
    val tts: OnDeviceTts?,
    val active: Boolean,
    val start: () -> Unit,
    val exit: () -> Unit,
)

/**
 * Own the heavy on-device voice engines once and share them: dictation loads once (the
 * composer needs it anyway) and voice mode reuses it instead of a second copy; the Kokoro
 * voice is built lazily on first entry into voice mode, then kept for instant re-entry.
 * [active] is true when the composer (not voice mode) owns the mic.
 */
@Composable
private fun rememberVoiceSession(): VoiceSession {
    val context = LocalContext.current
    // The recognizer is the process-wide warm engine (issue #388): shared with the wake overlay
    // and pre-warmed by the hotword service, so entering voice or dictation does not reload the
    // STT model. It is not closed here (it outlives any one screen); leaving just cancels capture.
    val dictation = remember { VoiceEngines.dictation(context) }
    // Saveable: a configuration change reopens voice mode (issue #441); its question is on the card.
    // A restore after process death (or a back-stack return) skips the permission gate, so a
    // restored voice mode is dropped unless the microphone is still granted.
    var voiceMode by rememberSaveable { mutableStateOf(false) }
    remember {
        val granted =
            ContextCompat.checkSelfPermission(context, Manifest.permission.RECORD_AUDIO) ==
                PackageManager.PERMISSION_GRANTED
        voiceMode = restoredVoiceMode(voiceMode, granted)
    }
    // A restored voice mode needs its voice at once, since the voice screen (and the card it draws)
    // waits for one.
    var tts by remember { mutableStateOf(if (voiceMode) OnDeviceTts(context.applicationContext) else null) }
    // The composer reaches the shared engine as an owned view like every voice surface (issue
    // #440): shown only while voice mode is not up, so the overlay or voice mode covers it and it
    // then neither consumes their finals nor cancels their capture.
    val composerDictation = rememberOwnedDictation(dictation, enabled = !voiceMode)
    DisposableEffect(Unit) {
        onDispose {
            composerDictation.cancel()
            tts?.close()
        }
    }
    return VoiceSession(
        dictation = dictation,
        composerDictation = composerDictation,
        tts = tts,
        active = !voiceMode,
        start = {
            if (tts == null) tts = OnDeviceTts(context.applicationContext)
            voiceMode = true
        },
        exit = {
            voiceMode = false
        },
    )
}

private fun activeChatTitle(state: ConversationUiState): String =
    state.chats.firstOrNull { it.id == state.selectedChatId }?.title?.ifBlank { null } ?: "New chat"

/**
 * The conversation's body: the transcript, its banners, and the composer.
 *
 * @param showActionError whether a failed drawer action's banner shows here; false while the
 *     drawer is open, which shows it itself (this one would sit behind the drawer's scrim).
 */
@Suppress("LongParameterList") // the two flags are defaulted; the rest is the screen's state and intents
@Composable
fun ConversationContent(
    state: ConversationUiState,
    onIntent: (ConversationIntent) -> Unit,
    voice: VoiceControls,
    onEnterVoiceMode: () -> Unit,
    modifier: Modifier = Modifier,
    showConfirmationCard: Boolean = true,
    showActionError: Boolean = true,
    banner: @Composable () -> Unit = {},
) {
    // A tap outside the text field and keyboard dismisses the keyboard, the usual pattern.
    val focusManager = LocalFocusManager.current
    Column(
        modifier =
            modifier
                .fillMaxSize()
                .imePadding()
                .pointerInput(Unit) { detectTapGestures(onTap = { focusManager.clearFocus() }) },
    ) {
        if (state.messages.isEmpty()) {
            EmptyConversation(
                onSuggestion = { onIntent(ConversationIntent.InputChanged(it)) },
                modifier = Modifier.weight(1f).fillMaxWidth(),
            )
        } else {
            MessageList(
                messages = state.messages,
                modifier = Modifier.weight(1f).fillMaxWidth(),
            )
        }
        if (state.linkStatus == LinkStatus.Offline) {
            OfflineBanner(onReconnect = { onIntent(ConversationIntent.Reconnect) })
        } else {
            state.error?.let { message ->
                ErrorBanner(
                    message = message,
                    onRetry = { onIntent(ConversationIntent.Retry) }.takeIf { state.canRetry },
                )
            }
        }
        // A failed drawer action has its own banner: its Retry runs that action again, never a
        // turn, so it can sit beside a failed turn's banner without either taking the other's.
        state.actionError?.takeIf { showActionError }?.let { message ->
            ErrorBanner(
                message = message,
                onRetry = { onIntent(ConversationIntent.RetryAction) },
                onDismiss = { onIntent(ConversationIntent.DismissActionError) },
            )
        }
        banner()
        // A high-risk tool asked for in a typed turn waits on its card, just above the composer.
        // The card reads the process-wide tool loop, not this screen's state: the background
        // tool loop is what suspends on the tap.
        // In-app voice mode draws the card itself over this screen, so it is not composed here
        // as well while voice mode is up: a hidden copy underneath would still reach TalkBack.
        if (showConfirmationCard) ToolConfirmationHost()
        // A conversation started inside a project says so until its first turn binds it.
        newChatInProjectHint(state)?.let { NewChatInProjectLine(it) }
        TranscriptPreview(voice)
        Composer(
            state = state,
            voice = voice,
            onEnterVoiceMode = onEnterVoiceMode,
            onIntent = onIntent,
        )
    }
}

@Composable
private fun MessageList(
    messages: List<ChatMessage>,
    modifier: Modifier = Modifier,
) {
    val listState = rememberLazyListState()
    val thresholdPx = with(LocalDensity.current) { ChatScrollFollow.THRESHOLD_DP.dp.roundToPx() }
    // Bottom-align the transcript so short conversations sit just above the composer. The list
    // follows the newest text while the reader is at (or near) the bottom, and stops following
    // once they scroll up to read; sending, or coming back to the bottom, follows again.
    var following by remember { mutableStateOf(true) }
    val followState by rememberUpdatedState(following)
    val userScroll =
        remember(listState, thresholdPx) {
            object : NestedScrollConnection {
                override fun onPreScroll(
                    available: Offset,
                    source: NestedScrollSource,
                ): Offset {
                    // Dragging down moves earlier text into view: the reader is leaving the bottom.
                    if (source == NestedScrollSource.UserInput && available.y > 0f) following = false
                    return Offset.Zero
                }

                override fun onPostScroll(
                    consumed: Offset,
                    available: Offset,
                    source: NestedScrollSource,
                ): Offset {
                    if (source == NestedScrollSource.UserInput) {
                        following = ChatScrollFollow.followsAfterUserScroll(listState.bottomGap(), thresholdPx)
                    }
                    return Offset.Zero
                }

                override suspend fun onPostFling(
                    consumed: Velocity,
                    available: Velocity,
                ): Velocity {
                    following = ChatScrollFollow.followsAfterUserScroll(listState.bottomGap(), thresholdPx)
                    return Velocity.Zero
                }
            }
        }
    var previousSize by remember { mutableIntStateOf(0) }
    LaunchedEffect(messages.size) {
        if (messages.isNotEmpty()) {
            following =
                ChatScrollFollow.followsAfterMessagesChanged(
                    previousSize = previousSize,
                    size = messages.size,
                    lastIsUser = messages.last().role == Role.User,
                    following = following,
                )
            if (following) listState.animateScrollToItem(messages.lastIndex)
        }
        previousSize = messages.size
    }
    // Any growth at the bottom (streamed text, the activity header opening, the keyboard
    // shrinking the viewport) shows up as a gap below the last item; close it while following.
    LaunchedEffect(listState) {
        snapshotFlow { listState.bottomGap() }.collect { gap ->
            if (followState && gap in 1 until Int.MAX_VALUE) listState.scrollBy(gap.toFloat())
        }
    }
    // Animate a freshly sent user message once (it rises out of the composer), without
    // replaying when older messages scroll back into view.
    val newestUser = messages.indexOfLast { it.role == Role.User }
    var animatedThrough by remember { mutableIntStateOf(-1) }
    val animateIndex = if (newestUser > animatedThrough) newestUser else -1
    LaunchedEffect(animateIndex) { if (animateIndex >= 0) animatedThrough = animateIndex }
    LazyColumn(
        state = listState,
        modifier = modifier.nestedScroll(userScroll),
        contentPadding = PaddingValues(16.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp, Alignment.Bottom),
    ) {
        items(count = messages.size, key = { it }) { index ->
            MessageBubble(message = messages[index], index = index, animateEntry = index == animateIndex)
        }
    }
}

/** Pixels of the newest item hidden below the viewport (see [ChatScrollFollow.gap]). */
private fun LazyListState.bottomGap(): Int {
    val info = layoutInfo
    val last = info.visibleItemsInfo.lastOrNull() ?: return 0
    return ChatScrollFollow.gap(
        lastIndex = info.totalItemsCount - 1,
        lastVisibleIndex = last.index,
        lastItemEnd = last.offset + last.size,
        viewportEnd = info.viewportEndOffset - info.afterContentPadding,
    )
}

@Composable
private fun MessageBubble(
    message: ChatMessage,
    index: Int,
    animateEntry: Boolean = false,
) {
    val isUser = message.role == Role.User
    val scale = LocalChatTextScale.current
    val base = MaterialTheme.typography.bodyLarge
    val style = base.copy(fontSize = base.fontSize * scale, lineHeight = base.lineHeight * scale)
    // The user's turn is a bubble; the reply spans the full width as rendered markdown, the
    // pattern text-heavy chat apps use so long, formatted answers read like a document.
    if (isUser) {
        UserBubble(message.content, style, animateEntry)
    } else {
        // A reply keeps its own rendered semantics: a heading, a list item, and a code block
        // each read better as themselves than flattened into one description of the markdown
        // source. That rules out attributing the reply the way the user's bubble is attributed,
        // since a contentDescription would have to replace what it describes. Grouping is what
        // is left: the reply is read through before the reader moves on, and the attributed
        // "You said" on the turn above it is what delimits one turn from the next.
        Column(modifier = Modifier.fillMaxWidth().traversalGroup()) {
            // Above the reply in the same column, one line tall, from the first frame of the turn
            // ("Working..." until a step arrives), so a header update never moves text already
            // shown. Expansion is remembered per message for the session.
            var activityOpen by rememberSaveable(index) { mutableStateOf(false) }
            if (hasHeader(message.activity, live = message.isStreaming, failed = message.failed)) {
                ActivityHeader(
                    items = message.activity,
                    live = message.isStreaming,
                    expanded = activityOpen,
                    onToggle = { activityOpen = !activityOpen },
                    failed = message.failed,
                )
            }
            MarkdownText(
                text = message.content,
                modifier = Modifier.fillMaxWidth().padding(vertical = 4.dp),
            )
        }
    }
}

@Composable
private fun UserBubble(
    text: String,
    style: TextStyle,
    animateEntry: Boolean,
) {
    // A freshly sent bubble grows out of the composer: it scales up from its bottom-right
    // corner (toward the Send button), sliding up and fading in with a little spring.
    val appear = remember { Animatable(if (animateEntry) 0f else 1f) }
    LaunchedEffect(Unit) {
        if (animateEntry) appear.animateTo(1f, spring(dampingRatio = 0.6f, stiffness = 320f))
    }
    // Let the bubble grow to most of the width (long messages reach almost to the left),
    // while short ones still hug their text. The right alignment is the only cue that this is
    // the user's turn, and alignment does not survive into a screen reader, so the whole bubble
    // reads as one attributed phrase (the text is plain, so nothing is lost by flattening it).
    BoxWithConstraints(modifier = Modifier.fillMaxWidth().readsAs(SpokenText.userTurn(text))) {
        val maxBubble = maxWidth * 0.92f
        Row(modifier = Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.End) {
            Surface(
                color = MaterialTheme.colorScheme.primary,
                shape = RoundedCornerShape(topStart = 20.dp, topEnd = 20.dp, bottomStart = 20.dp, bottomEnd = 6.dp),
                modifier =
                    Modifier
                        .widthIn(max = maxBubble)
                        .graphicsLayer {
                            val p = appear.value
                            alpha = p
                            // Rise from well below (the composer/Send direction) and settle,
                            // with a gentle grow from the bottom-right corner toward the button.
                            val s = 0.6f + 0.4f * p
                            scaleX = s
                            scaleY = s
                            translationY = (1f - p) * 90f
                            transformOrigin = TransformOrigin(1f, 1f)
                        },
            ) {
                Text(
                    text = text,
                    color = MaterialTheme.colorScheme.onPrimary,
                    style = style,
                    modifier = Modifier.padding(horizontal = 16.dp, vertical = 11.dp),
                )
            }
        }
    }
}

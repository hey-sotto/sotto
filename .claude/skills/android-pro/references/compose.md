# Compose correctness

Boundary: this is about correct, performant Compose code, not Material 3 visual design (use the `material-3` skill for colors, tokens, components, theming).

## State and unidirectional data flow

One screen owns one immutable state; the composable renders it and sends events up. Business logic lives in the ViewModel, never in the composition.

```kotlin
// State: immutable, one object, sealed where it has distinct modes.
data class ChatUiState(
    val messages: List<Message> = emptyList(),
    val input: String = "",
    val isSending: Boolean = false,
)

// ViewModel exposes StateFlow + takes intents; it does NOT expose mutable state.
class ChatViewModel(...) : ViewModel() {
    private val _state = MutableStateFlow(ChatUiState())
    val state: StateFlow<ChatUiState> = _state.asStateFlow()
    fun onIntent(intent: ChatIntent) { ... }
}
```

- **Hoist to the right level.** Stateless composables take `value` + `onValueChange`; only the screen root holds the ViewModel. A leaf that reaches for a ViewModel is a smell.
- **Do not mutate collections inside state.** Emit a new list (`_state.update { it.copy(messages = it.messages + msg) }`), never `mutableStateListOf` that you also expose as immutable and mutate behind the scenes.
- **One-shot effects (navigation, snackbars, toasts) are not state.** Deliver them on a `Channel`/`SharedFlow` of events, not as a boolean in UiState you have to remember to reset. Re-reading a state flag replays the effect on rotation.

## Recomposition and stability

Compose skips a composable only when all its parameters are **stable** and unchanged. Unstable params defeat skipping and cause over-recomposition.

- **Unstable by default:** `List`/`Map`/`Set` interfaces (the runtime cannot prove immutability), types from modules without Compose metadata, `var` in a class, function types that capture unstable values.
- **Fixes:** use `kotlinx.collections.immutable` (`ImmutableList`) or annotate a genuinely-immutable holder with `@Immutable` / `@Stable`; keep data classes all-`val` with stable fields; enable strong-skipping (Compose compiler) so unstable-typed but unchanged args still skip.

```kotlin
// BAD: List param is unstable -> MessageRow never skips even when its message is unchanged.
@Composable fun MessageList(messages: List<Message>) { ... }

// GOOD: ImmutableList is stable; rows skip on unrelated state changes.
@Composable fun MessageList(messages: ImmutableList<Message>) { ... }
```

- **`remember` to keep an object across recomposition;** `remember(key)` to recreate it when `key` changes. Forgetting the key means stale captured values; a wrong key means needless recreation.
- **`derivedStateOf` when a value is computed from state but changes less often than the state it reads** (e.g. `isScrolledToBottom` from a scroll position). Without it, every scroll pixel recomposes readers.

```kotlin
val showScrollButton by remember {
    derivedStateOf { listState.firstVisibleItemIndex > 2 }
}
```

- **Lazy lists need stable `key`s** (`items(msgs, key = { it.id })`) or item state (and animations) attach to the wrong row on insert/remove.
- **Do not read state higher than needed.** Reading `state.value` at the screen root recomposes the whole tree; pass the slice, or defer the read into a lambda (`Modifier.offset { }`, `graphicsLayer { }`) so only layout/draw re-runs, not composition.
- **Never allocate in composition** (no `SimpleDateFormat()`, no sorting a list) without `remember`; it re-runs every frame.

## Side effects

The composition body must be pure. Anything that reaches outside (start a coroutine, subscribe, log once) goes through an effect API:

| Need | API |
|---|---|
| Run suspend work tied to composition, keyed | `LaunchedEffect(key)` |
| Read the latest value inside a long-lived effect without restarting it | `rememberUpdatedState` |
| Set up + tear down a non-suspend resource (listener, callback) | `DisposableEffect(key) { ... onDispose { } }` |
| Convert external callbacks/Flows into state | `produceState` |
| Observe Compose state as a Flow | `snapshotFlow { }` |
| Run after every successful composition (rare) | `SideEffect` |

```kotlin
// BAD: launches a new collector on every recomposition.
viewModelScope.launch { ... } // called from composition body

// GOOD: one launch, restarts only if id changes.
LaunchedEffect(id) { viewModel.load(id) }
```

- **`LaunchedEffect(Unit)` runs once per entry;** if you need the newest lambda inside it without restarting, wrap it in `rememberUpdatedState`.
- **Collect flows lifecycle-aware:** `collectAsStateWithLifecycle()` (not plain `collectAsState()`) so collection stops in the background and does not burn work or leak.

## Accessibility (code, not aesthetics)

- **Icon-only controls need a label** or they are invisible to TalkBack: `IconButton(onClick) { Icon(icon, contentDescription = "Send") }`. Decorative images take `contentDescription = null`.
- **Merge semantics** on a composite control (`Modifier.semantics(mergeDescendants = true)`) so it reads as one node.
- **Touch targets** at least 48dp (`Modifier.minimumInteractiveComponentSize()` or sizing); do not rely on the icon glyph size.
- **`Modifier.testTag("...")`** on nodes your Compose tests query, so tests do not depend on visible text/copy.

## Common mistakes

| Symptom | Cause | Fix |
|---|---|---|
| UI "recomposes too much", jank | unstable `List`/lambda params | `ImmutableList`, `@Immutable`, hoist lambdas into `remember` |
| Toast/nav fires again on rotation | one-shot effect modeled as state | events on a `Channel`/`SharedFlow` |
| Stale value inside `LaunchedEffect` | missing `rememberUpdatedState` or wrong key | key the effect, or wrap the captured value |
| Item animation jumps to wrong row | no `key` in lazy list | `items(list, key = { it.id })` |
| Work continues in background | `collectAsState()` not lifecycle-aware | `collectAsStateWithLifecycle()` |
| Reformat/allocation every frame | object created in composition | wrap in `remember` |

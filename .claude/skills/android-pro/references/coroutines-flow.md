# Coroutines and Flow

## Structured concurrency and scope

Every coroutine belongs to a scope that owns its lifetime. Launching outside a scope leaks work.

- **`viewModelScope`** for work that should die with the ViewModel. **A lifecycle scope** (`lifecycleScope` + `repeatOnLifecycle`) for UI-tied collection. **Never `GlobalScope`** in app code: it outlives everything and cannot be cancelled or tested.
- **`runBlocking` is for `main()` and tests only.** In production it blocks the thread (an ANR on the main thread).
- **A parent waits for its children.** Use `coroutineScope { }` to fan out and join; a failure in one child cancels siblings. Use `supervisorScope { }` when one child failing must not cancel the others.

```kotlin
// BAD: leaks, uncancellable, untestable.
GlobalScope.launch { repository.sync() }

// GOOD: bound to the ViewModel, cancelled on clear.
viewModelScope.launch { repository.sync() }
```

## Main-safety and dispatchers

A suspend function must be safe to call from the main thread. Push blocking or CPU work off it with `withContext`, at the lowest level (inside the function), not at the call site.

```kotlin
// GOOD: callers never think about threads.
suspend fun readFile(path: String): String = withContext(Dispatchers.IO) {
    File(path).readText()
}
```

- **Inject dispatchers** (`class Repo(private val io: CoroutineDispatcher = Dispatchers.IO)`) so tests can substitute a test dispatcher. Hardcoded `Dispatchers.IO` is untestable.
- `Dispatchers.Default` for CPU work, `IO` for blocking IO, `Main` for UI. Do not wrap already-suspend library calls (Room, Retrofit, Ktor) in `withContext(IO)`; they are already main-safe.

## Cancellation is cooperative

Cancellation only takes effect at suspension points. Tight loops must check.

```kotlin
while (isActive) { ... }        // cooperates with cancellation
ensureActive()                  // throw if cancelled, between chunks of work
// Never swallow CancellationException:
try { ... } catch (e: CancellationException) { throw e } catch (e: Exception) { handle(e) }
```

Catching a broad `Exception` around a suspend call silently eats cancellation and breaks structured concurrency. Rethrow `CancellationException`.

## Flow: cold vs hot

- **Cold flow** (`flow { }`, most operators): does nothing until collected, restarts per collector. Good for one request/stream.
- **Hot flow** (`StateFlow`, `SharedFlow`): emits regardless of collectors, shared. `StateFlow` for state (always has a value, conflates), `SharedFlow` for events.

Expose read-only, never the mutable backing:

```kotlin
private val _state = MutableStateFlow(UiState())
val state: StateFlow<UiState> = _state.asStateFlow()   // not the Mutable type
```

- **Turn a cold flow into shared UI state with `stateIn`:**

```kotlin
val items: StateFlow<List<Item>> = repository.itemsFlow()
    .stateIn(
        scope = viewModelScope,
        started = SharingStarted.WhileSubscribed(5_000), // survive config change, stop when truly gone
        initialValue = emptyList(),
    )
```

`WhileSubscribed(5000)` is the right default: it keeps the upstream alive across a rotation (a brief gap) but stops it when the screen is really gone. `Eagerly`/`Lazily` never stop and can leak.

- **`flowOn(dispatcher)`** changes the dispatcher of the **upstream** (everything before it). Put it near the source.
- **`catch { }`** handles upstream errors (it does not catch downstream/collector errors); emit a fallback or an error state, do not let the flow just die.
- **`retryWhen { cause, attempt -> ... }`** for transient failures with backoff.
- **Operators:** `map`/`filter`/`combine`/`flatMapLatest` (cancel the previous inner flow on a new value, ideal for search-as-you-type); `debounce`, `distinctUntilChanged`, `conflate`/`buffer` for backpressure.

## Collecting on the UI

Collect lifecycle-aware so collection pauses in the background:

```kotlin
// Compose
val state by viewModel.state.collectAsStateWithLifecycle()

// View system
lifecycleScope.launch {
    repeatOnLifecycle(Lifecycle.State.STARTED) {
        viewModel.state.collect { render(it) }
    }
}
```

Plain `collect` in `lifecycleScope.launch { }` keeps running while the app is backgrounded, wasting work and risking crashes on dead views.

## Common mistakes

| Symptom | Cause | Fix |
|---|---|---|
| Work leaks past the screen | `GlobalScope` or plain `launch` on a lifecycle scope | `viewModelScope` / `repeatOnLifecycle` |
| ANR / frozen UI | blocking or `runBlocking` on Main | `withContext(Dispatchers.IO/Default)` |
| Cancellation ignored | `catch (e: Exception)` swallows `CancellationException` | rethrow it first |
| Flow never stops / leaks | `SharingStarted.Eagerly`, or `collect` not lifecycle-aware | `WhileSubscribed(5000)`, `collectAsStateWithLifecycle` |
| Duplicate in-flight requests on fast input | `map`/`flatMapConcat` | `flatMapLatest` (+ `debounce`) |
| Untestable timing | hardcoded `Dispatchers.*` | inject the dispatcher |

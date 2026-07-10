# Testing

## Design for testability first

A test problem is usually a design problem. Before mocking, check that dependencies are injected and fakeable.

- **Inject collaborators** (repositories, dispatchers, clocks) through the constructor. A ViewModel that news up its own repository or reads `Dispatchers.IO` directly cannot be tested in isolation.
- **Prefer fakes over mocks.** A hand-written `FakeRepository` that returns real data models is more robust and readable than a mockito graph that asserts call order. Mocks couple tests to implementation.
- **Test behavior through the public surface** (intents in, state out), not private methods.

## Coroutines: never use a real delay

Use `kotlinx-coroutines-test`. `runTest` provides a virtual clock that skips delays and fails on leaked coroutines.

```kotlin
@Test
fun sendingSetsThenClearsBusy() = runTest {
    val vm = ChatViewModel(repo = FakeRepo(), io = StandardTestDispatcher(testScheduler))
    vm.onIntent(ChatIntent.Send("hi"))
    advanceUntilIdle()               // run scheduled work to completion, virtually
    assertFalse(vm.state.value.isSending)
}
```

- **`StandardTestDispatcher`** queues coroutines; you advance the clock (`advanceUntilIdle()`, `advanceTimeBy(...)`) to control ordering, best for asserting intermediate states. **`UnconfinedTestDispatcher`** runs eagerly to the first suspension, best when you only care about the end state.
- **Replace the Main dispatcher** for anything using `viewModelScope`/`Dispatchers.Main`, with a JUnit rule:

```kotlin
class MainDispatcherRule(
    private val dispatcher: TestDispatcher = UnconfinedTestDispatcher(),
) : TestWatcher() {
    override fun starting(d: Description) = Dispatchers.setMain(dispatcher)
    override fun finished(d: Description) = Dispatchers.resetMain()
}
```

- **A real `delay` or `Thread.sleep` in a test is a bug.** It makes the suite slow and flaky. The virtual clock exists so you never wait.

## Flow: assert with Turbine

Testing a Flow by collecting into a list races the emission. Turbine makes it deterministic.

```kotlin
@Test
fun emitsLoadingThenData() = runTest {
    viewModel.state.test {                 // Turbine
        assertEquals(UiState(loading = true), awaitItem())
        assertEquals(UiState(items = data), awaitItem())
        cancelAndIgnoreRemainingEvents()
    }
}
```

`awaitItem()`, `awaitError()`, `expectNoEvents()` assert exactly what arrived and when. Always `cancelAndIgnoreRemainingEvents()` (or `awaitComplete()`) so the test does not hang on a hot flow.

## Compose UI tests: query by semantics

```kotlin
@get:Rule val composeRule = createComposeRule()

@Test
fun tappingSendClearsInput() {
    composeRule.setContent { ChatScreen(state = state, onIntent = onIntent) }
    composeRule.onNodeWithContentDescription("Send").performClick()
    composeRule.onNodeWithTag("composer").assertTextEquals("")
}
```

- Query by `onNodeWithText` / `onNodeWithContentDescription` / `onNodeWithTag`, not by pixel position. This is why accessibility semantics and `testTag`s matter (see `compose.md`).
- `createComposeRule()` (no activity) for a pure composable; `createAndroidComposeRule<Activity>()` when you need the real activity.
- Compose auto-syncs with idling; do not add sleeps.

## What to test

- **ViewModel:** each intent produces the right state sequence, including error and cancel paths.
- **Repository/use case:** mapping, error handling, dispatcher use (with an injected test dispatcher).
- **Composable:** it renders each state and emits the right intents on interaction, not styling.
- Skip trivial getters and framework code. Test behavior and edge cases, not coverage numbers.

## Common mistakes

| Symptom | Cause | Fix |
|---|---|---|
| Flaky / slow suite | real `delay`/`sleep`, or collecting a Flow into a list | `runTest` virtual clock; Turbine |
| `viewModelScope` work never runs in test | Main dispatcher not replaced | `MainDispatcherRule` (`Dispatchers.setMain`) |
| Test hangs | awaiting a hot flow that never completes | `cancelAndIgnoreRemainingEvents()` |
| Brittle mockito call-order asserts | mocks over fakes | hand-written fake returning real models |
| UI test breaks when copy changes | querying by visible text | `testTag` + semantics |

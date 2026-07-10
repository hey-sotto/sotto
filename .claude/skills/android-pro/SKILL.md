---
name: android-pro
description: Use when reading, writing, or reviewing Android code in Kotlin or Jetpack Compose, especially for recomposition and stability issues, coroutine and Flow correctness, lifecycle-aware collection, testable ViewModel and UiState design, flaky or timing-dependent tests, and modern-API hygiene. Covers code correctness, not visual design.
---

# Android Pro

## Overview

A review guide for modern Android code (Kotlin + Jetpack Compose + coroutines). It catches the correctness, concurrency, lifecycle, and testability problems that a design-system skill does not: unstable recomposition, leaked or main-blocking coroutines, cold-vs-hot Flow mistakes, ViewModels that cannot be tested, and deprecated APIs.

**Boundary:** this skill is about code, not looks. For Material 3 visual design (color roles, tokens, typography scale, components, theming, MD3 compliance), use the **`material-3`** skill instead. The two compose cleanly: `material-3` decides what a screen looks like, `android-pro` decides whether the code behind it is correct, concurrent-safe, and testable.

## When to use

- Writing or reviewing any Compose UI, ViewModel, repository, or coroutine code.
- Symptoms: janky scrolling, "recomposes too much", `mutableStateOf` read in the wrong place, `GlobalScope`, `runBlocking` on the main thread, a Flow that never emits or emits forever, a ViewModel that leaks work across a config change, a test that needs a real `delay` or passes only sometimes.

## Review checklist

Work top to bottom. For a partial review, load only the reference for the concern in front of you; each reference is self-contained.

1. **State and unidirectional data flow** — one immutable UI state, events flow up, state flows down; state hoisted to the right level; no business logic in composables. -> `references/compose.md`
2. **Recomposition and stability** — stable/immutable params, skippable composables, `remember` / `derivedStateOf` / `key` used correctly, no unstable lambdas or collections in hot paths. -> `references/compose.md`
3. **Side effects** — `LaunchedEffect`, `rememberUpdatedState`, `DisposableEffect`, `produceState`, `snapshotFlow` used for the right job; no side effects in the composition body. -> `references/compose.md`
4. **Coroutines** — structured concurrency, the right scope (`viewModelScope` / a lifecycle scope), main-safety with `withContext`, cooperative cancellation, no `GlobalScope` or production `runBlocking`. -> `references/coroutines-flow.md`
5. **Flow** — cold vs hot understood, `StateFlow` / `SharedFlow` exposed correctly, `stateIn(WhileSubscribed(5000))`, `flowOn`, `catch`, and lifecycle-aware collection (`collectAsStateWithLifecycle` / `repeatOnLifecycle`). -> `references/coroutines-flow.md`
6. **Testability and tests** — dependencies injected and fakeable, `runTest` + a test dispatcher (never a real delay), `Dispatchers.setMain`, Turbine for Flow, fakes over mocks, Compose UI tests via semantics. -> `references/testing.md`
7. **Kotlin hygiene** — null-safety without `!!`, immutability, sealed types for state, exhaustive `when`, typed errors, idioms that read as current Kotlin. -> `references/kotlin.md`
8. **Accessibility** — content descriptions and merged semantics, sufficient touch targets, `testTag` for tests, no icon-only controls invisible to TalkBack. -> `references/compose.md`

## How to report

Report only genuine problems, ordered most-severe first, each with the file, the concrete failure it causes, and the fix. Do not invent issues or nitpick style that a formatter already owns (ktlint/detekt). Correctness and concurrency findings outrank taste.

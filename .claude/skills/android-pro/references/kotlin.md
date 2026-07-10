# Kotlin hygiene

Idioms that make Android code correct and current. Formatting and simple lint (ktlint/detekt) own style; this covers judgment.

## Null-safety without escape hatches

- **`!!` is a bug marker.** It converts "I did not model this" into a crash. Replace with `?.`, `?:`, `requireNotNull(x) { "why" }`, or restructure so the type is non-null.
- **Guard platform types** (values from Java/Android APIs are `T!`, nullability unknown): assign them to an explicit nullable type at the boundary and handle null once, rather than letting `T!` flow in and NPE later.

```kotlin
// BAD
val name = user.profile!!.displayName!!
// GOOD
val name = user.profile?.displayName ?: "Anonymous"
```

## Immutability by default

- `val` over `var`; expose read-only interfaces (`List`, `Map`, `Set`) not `MutableList`.
- Model data with `data class` (all `val`), identity/wrapper with `value class` (zero-cost), closed hierarchies with `sealed interface` / `sealed class`.

## Sealed types for state and results

Model "one of a fixed set of shapes" as a sealed hierarchy and let `when` be exhaustive, so a new case is a compile error, not a silent fallthrough.

```kotlin
sealed interface LoadState<out T> {
    data object Loading : LoadState<Nothing>
    data class Success<T>(val value: T) : LoadState<T>
    data class Failure(val error: AppError) : LoadState<Nothing>
}

// Exhaustive when as an expression: adding a case forces this to be updated.
val text = when (state) {
    LoadState.Loading -> "..."
    is LoadState.Success -> state.value.toString()
    is LoadState.Failure -> state.error.message
}
```

- **Use `when` as an expression** (assigned or returned) so the compiler enforces exhaustiveness. A statement-position `when` does not.

## Errors

- Prefer typed results (a sealed `Result`/`Either`, or Kotlin's `Result<T>` for local use) over throwing across layers; reserve exceptions for truly exceptional/programmer errors.
- `require(...)` for argument preconditions (throws `IllegalArgumentException`), `check(...)` for state invariants (`IllegalStateException`). Both read better than a hand-thrown `if`.
- Never catch `Exception` (or `Throwable`) broadly and swallow it; at minimum log, and always rethrow `CancellationException` in suspend code (see `coroutines-flow.md`).

## Idioms, used with restraint

- **Scope functions** carry intent: `let` (transform/null-guard a value), `apply` (configure and return the receiver), `also` (side effect in a chain), `run`/`with` (call methods on a receiver). Do not nest them into unreadable towers, one clear level beats three clever ones.
- **`sequence`/`asSequence()`** for long or multi-step transformation chains (lazy, one pass); a plain `List` chain allocates an intermediate list per operator.
- Prefer expression bodies, destructuring, and standard-library operators (`associateBy`, `groupBy`, `firstOrNull`) over manual loops when they read clearly.
- Extension functions to add focused behavior to a type you do not own, kept in a sensibly named file, not a giant `Extensions.kt` dumping ground.

## Common mistakes

| Symptom | Cause | Fix |
|---|---|---|
| Random NPE in production | `!!` or unguarded platform type | `?.`/`?:`/`requireNotNull`, guard at the boundary |
| New enum/case silently ignored | statement-position `when`, non-sealed type | sealed hierarchy + `when` as expression |
| Caller can mutate internal state | exposing `MutableList`/`var` | expose `List`/`val`, copy on write |
| Swallowed failures | broad `catch (e: Exception)` | handle specifically, rethrow cancellation, log |
| Unreadable chains | nested scope functions | one level, or a named local |

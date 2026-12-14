// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.tools

import android.Manifest
import android.content.Context
import android.provider.ContactsContract
import android.util.Log
import com.doyledit.sotto.voice.bias.Phonetics
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.withContext
import kotlinx.serialization.json.JsonElement
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import java.text.Normalizer
import java.util.Locale

/**
 * One phone number on a contact, with the type label the owner sees in their address book.
 *
 * Arguments:
 *     number: The number as stored on the contact, in whatever shape it was typed.
 *     label: The type label, such as `mobile`, `home`, or a custom label.
 */
data class ContactNumber(val number: String, val label: String)

/**
 * One contact as the resolver sees it.
 *
 * Arguments:
 *     displayName: The name the address book shows.
 *     nicknames: Every nickname the contact has.
 *     numbers: Every phone number on the contact.
 *     key: The contact's lookup key, which keys sotto's own [ContactHistory]. Empty when unknown.
 *     starred: Whether the owner starred the contact (a favorite).
 *     pinned: The contact's pinned position among favorites, 1 first; 0 or less when unpinned.
 *     namedInRelation: Whether a relation row (mother, spouse, ...) names this contact.
 */
data class ContactEntry(
    val displayName: String,
    val nicknames: List<String> = emptyList(),
    val numbers: List<ContactNumber> = emptyList(),
    val key: String = "",
    val starred: Boolean = false,
    val pinned: Int = 0,
    val namedInRelation: Boolean = false,
)

/** Where the resolver reads contacts from. The device implementation is [ContentResolverContactSource]. */
fun interface ContactSource {
    /** Every contact that has at least one phone number. Blocking: call it off the main thread. */
    fun all(): List<ContactEntry>
}

/** What a recipient string turned out to mean (docs/specs/tools.md section 6.2, contacts). */
sealed interface ContactResolution {
    /**
     * One dialable number.
     *
     * Arguments:
     *     e164: The normalized number: digits, with a leading `+` when the input had one.
     *     label: How to name it to the owner, such as `Mom (mobile)`, or the number itself when
     *         the input was already a number.
     */
    data class Number(val e164: String, val label: String) : ContactResolution

    /**
     * More than one contact or number fits. Never guessed: the model asks the owner which.
     *
     * Arguments:
     *     choices: One label per candidate, such as `Mom (mobile)`. Safe to send to the Mac: a
     *         phone number typed into a name is masked.
     *     singleContact: Whether every candidate is a number of one contact.
     */
    data class Ambiguous(val choices: List<String>, val singleContact: Boolean = false) : ContactResolution

    /** Nothing in the address book fits. */
    data object NotFound : ContactResolution
}

/**
 * Turns the `to` argument of `send_sms` and `place_call` into a number (docs/specs/tools.md
 * section 6.2). Input that looks like a phone number is normalized and used as is. Anything else
 * is a name: an exact display name or nickname first, then the exact label of a number the
 * owner was just offered (`Mom (mobile)`), then a unique prefix. Matching ignores case, accents,
 * punctuation, and emoji, so `mom`, `Mom `, and a contact saved as `Mom ❤️` are the same name,
 * and `jose` finds `José`.
 *
 * A one-word name that matched is widened before it is answered (issue #450): it also offers
 * contacts whose first name sounds the same (`jon` offers both Johns) and one-word names it is a
 * prefix of (`mo` offers Mom), because the recognizer can spell either way. Widening never
 * creates a match on its own.
 *
 * A name that fits more than one number is [ContactResolution.Ambiguous], whether the numbers
 * belong to one contact or to several. The resolver never picks one: texting or calling the
 * wrong person is the failure this exists to prevent.
 *
 * Arguments:
 *     source: The contact book to search.
 */
class ContactResolver(private val source: ContactSource) {
    /**
     * Resolve [to].
     *
     * Arguments:
     *     to: A phone number or a contact name.
     */
    fun resolve(to: String): ContactResolution {
        if (looksLikeNumber(to)) {
            val number = normalizeNumber(to)
            return ContactResolution.Number(number, number)
        }
        return resolveName(foldName(to), foldLabel(to))
    }

    /** Exact name, then an offered choice repeated back, then leading whole words: the first tier with a hit wins. */
    private fun resolveName(
        wanted: String,
        wantedLabel: String,
    ): ContactResolution {
        val candidates = source.all().filter { it.numbers.isNotEmpty() }
        val numbers = labelled(candidates)
        // A one-letter word is no name: punctuation splits "D'Angelo" and "J. Smith" into "d" and
        // "j", which would let a single letter pick a contact. The exact tier still matches them.
        val words = wanted.split(' ').takeIf { list -> list.all { it.length >= MIN_WORD_LENGTH } }.orEmpty()
        val byName = candidates.indices.filter { wanted in names(candidates[it]) }
        val byLabel = numbers.filter { wantedLabel.isNotEmpty() && it.matchesLabel(wantedLabel) }
        val byWords =
            candidates.indices.filter { index ->
                words.isNotEmpty() && names(candidates[index]).any { startsWithWords(it, words) }
            }
        return when {
            byName.isNotEmpty() -> fromNumbers(numbers.filter { it.owner in widen(byName, words, candidates) })
            byLabel.isNotEmpty() -> fromNumbers(byLabel)
            byWords.isNotEmpty() -> fromNumbers(numbers.filter { it.owner in widen(byWords, words, candidates) })
            else -> ContactResolution.NotFound
        }
    }

    /**
     * [matched] plus the contacts a one-word name could just as well have meant (issue #450), so
     * the owner is asked rather than one of them being picked: every contact whose first name
     * sounds the same (`jon` also offers both Johns, `sarah` also offers Sara), and every
     * one-word name it is a prefix of (`mo` also offers Mom, since the recognizer hears "text
     * Mom" as `TEXT MO` when a Mo is boosted). This only ever widens a match the tiers already
     * made; it never creates one, or `sera` would find Sara.
     */
    private fun widen(
        matched: List<Int>,
        words: List<String>,
        candidates: List<ContactEntry>,
    ): Set<Int> {
        val word = words.singleOrNull() ?: return matched.toSet()
        val alike =
            candidates.indices.filter { index ->
                names(candidates[index]).any { name ->
                    val first = name.substringBefore(' ')
                    Phonetics.homophone(first, word) || (' ' !in name && name != word && name.startsWith(word))
                }
            }
        return matched.toSet() + alike
    }

    /**
     * The lookup key of the one contact that owns [number], or null when none or several do, or
     * the owner has no key. Used to count a text or call that already ran toward
     * [ContactHistory], so the prepared number (not the spoken name) is what it is matched on.
     *
     * Arguments:
     *     number: A dialable number, in any formatting.
     */
    fun contactKeyFor(number: String): String? {
        val wanted = significantDigits(number)
        if (wanted.length < MIN_DIGITS) return null
        return source
            .all()
            .filter { contact -> contact.numbers.any { significantDigits(it.number) == wanted } }
            .map { it.key }
            .distinct()
            .singleOrNull()
            ?.takeIf(String::isNotEmpty)
    }

    /**
     * Whether [name] begins with exactly [words], each a whole word: "jose" opens "jose garcia",
     * but "dan" does not open "daniela". A fragment of a word never counts, or "text Dan" would
     * text Daniela and one letter would list the address book.
     */
    private fun startsWithWords(
        name: String,
        words: List<String>,
    ): Boolean = name.split(' ').take(words.size) == words

    private fun names(contact: ContactEntry): List<String> =
        (listOf(contact.displayName) + contact.nicknames).map(::foldName).filter(String::isNotEmpty)

    private fun fromNumbers(numbers: List<Labelled>): ContactResolution {
        val unique = numbers.distinctBy { it.dedupeKey }
        return when (unique.size) {
            0 -> ContactResolution.NotFound
            1 -> unique.single().let { ContactResolution.Number(it.e164, it.label) }
            else -> ContactResolution.Ambiguous(unique.map { it.shared }, unique.map { it.owner }.distinct().size == 1)
        }
    }

    /**
     * Every number of [contacts], each labelled like `Mom (mobile)`. Two numbers whose labels
     * would read the same get an ordinal instead (`Mom (mobile, #1)`, `Mom (mobile, #2)`), assigned
     * by sorting on the number so it is stable. The number itself never appears in a label: the
     * labels are what the model sees, and it is relayed off the phone.
     */
    private fun labelled(contacts: List<ContactEntry>): List<Labelled> {
        val all =
            contacts.flatMapIndexed { index, contact ->
                contact.numbers.map { number ->
                    val kind = number.label.trim().ifEmpty { "other" }
                    Labelled(contact.displayName.trim(), kind, normalizeNumber(number.number), index)
                }
            }.distinctBy { it.plainLabel to it.dedupeKey }
        // Grouped on the masked label: two names that differ only in a typed number read the same
        // to the Mac, so they need ordinals to be told apart there.
        val clashing = all.groupBy { it.sharedPlain }.filterValues { it.size > 1 }
        return all.map { entry ->
            val group = clashing[entry.sharedPlain] ?: return@map entry
            // Sorted on the significant digits, not the string: the provider's formatting of one
            // number ("+1 415..." or "415...") must not move a sibling's ordinal.
            entry.copy(ordinal = group.sortedBy { it.dedupeKey }.indexOf(entry) + 1)
        }
    }

    private data class Labelled(
        val name: String,
        val kind: String,
        val e164: String,
        val owner: Int,
        val ordinal: Int? = null,
    ) {
        /** The label before any ordinal, such as `Mom (mobile)`. */
        val plainLabel: String get() = "$name ($kind)"

        /** The label as saved: `Mom (mobile)`, or `Mom (mobile, #2)` when two would read the same. */
        val label: String get() = if (ordinal == null) plainLabel else "$name ($kind, #$ordinal)"

        /** [label] with any phone number masked: the form that goes to the Mac. */
        val shared: String get() = PhoneNumberMask.mask(label)

        /** [plainLabel] with any phone number masked. */
        val sharedPlain: String get() = PhoneNumberMask.mask(plainLabel)

        /**
         * Whether [wanted] (a folded label the model repeated back) names this number: the label
         * with or without its ordinal, as saved or as masked for the Mac. A contact whose name
         * folds to nothing (emoji only) is never matched this way, or its bare type word
         * ("mobile") would pick it.
         */
        fun matchesLabel(wanted: String): Boolean =
            foldName(name).isNotEmpty() &&
                listOf(label, plainLabel, shared, sharedPlain).any { foldLabel(it) == wanted }

        /** Two stored copies of one number (different formatting, a synced duplicate) are one. */
        val dedupeKey: String get() = e164.filter(Char::isDigit).takeLast(SIGNIFICANT_DIGITS)
    }

    companion object {
        /** Digits compared when deciding two stored numbers are the same one. */
        private const val SIGNIFICANT_DIGITS = 10

        /** Fewest digits that make a string a number rather than a name; 112 and 911 qualify. */
        private const val MIN_DIGITS = 3

        private val NUMBER_SHAPE = Regex("""\+?[\d\s().\-]+""")
        private val COMBINING_MARKS = Regex("""\p{Mn}+""")
        private val NOT_NAME_CHARACTERS = Regex("""[^\p{L}\p{N}\s]+""")

        // A label keeps its "#", so the ordinal "(mobile, #2)" cannot fold to the same text as a
        // custom type that is literally called "mobile 2".
        private val NOT_LABEL_CHARACTERS = Regex("""[^\p{L}\p{N}\s#]+""")

        /** Shortest word the whole-word tier accepts. */
        private const val MIN_WORD_LENGTH = 2
        private val WHITESPACE = Regex("""\s+""")

        /** Whether [raw] is a phone number as typed or spoken, not a name. */
        fun looksLikeNumber(raw: String): Boolean {
            val text = raw.trim()
            return NUMBER_SHAPE.matches(text) && text.count(Char::isDigit) >= MIN_DIGITS
        }

        /** The trailing digits two stored copies of one number share. */
        private fun significantDigits(raw: String): String {
            val digits = normalizeNumber(raw).filter(Char::isDigit)
            return digits.takeLast(SIGNIFICANT_DIGITS)
        }

        /** Strip a number to its dialable form: digits, with a leading `+` kept. */
        fun normalizeNumber(raw: String): String {
            val text = raw.trim()
            val digits = text.filter(Char::isDigit)
            return if (text.startsWith("+")) "+$digits" else digits
        }

        /** Fold a name for comparison: no accents, case, punctuation, or emoji; single spaces. */
        internal fun foldName(raw: String): String = fold(raw, NOT_NAME_CHARACTERS)

        /** Like [foldName] but keeping "#", for comparing a label the model repeated back. */
        internal fun foldLabel(raw: String): String = fold(raw, NOT_LABEL_CHARACTERS)

        private fun fold(
            raw: String,
            dropped: Regex,
        ): String {
            val unaccented = COMBINING_MARKS.replace(Normalizer.normalize(raw, Normalizer.Form.NFD), "")
            return dropped.replace(unaccented.lowercase(Locale.ROOT), " ")
                .let { WHITESPACE.replace(it, " ") }
                .trim()
        }
    }
}

/**
 * The device [ContactSource], reading `ContactsContract`. Needs `READ_CONTACTS`; without it the
 * query throws, so callers check the grant first ([RecipientResolver] does). Not unit-tested
 * (it needs a real provider); the resolver's logic is tested over a fake source.
 */
class ContentResolverContactSource(context: Context) : ContactSource {
    private val resolver = context.applicationContext.contentResolver
    private val resources = context.applicationContext.resources

    override fun all(): List<ContactEntry> {
        val nicknames = dataNames(ContactsContract.CommonDataKinds.Nickname.CONTENT_ITEM_TYPE)
        val relationNames =
            dataNames(ContactsContract.CommonDataKinds.Relation.CONTENT_ITEM_TYPE)
                .values
                .flatten()
                .map(ContactResolver::foldName)
                .toSet()
        val numbers = linkedMapOf<Long, MutableList<ContactNumber>>()
        val details = mutableMapOf<Long, Details>()
        val projection =
            arrayOf(
                ContactsContract.CommonDataKinds.Phone.CONTACT_ID,
                ContactsContract.CommonDataKinds.Phone.DISPLAY_NAME,
                ContactsContract.CommonDataKinds.Phone.NUMBER,
                ContactsContract.CommonDataKinds.Phone.TYPE,
                ContactsContract.CommonDataKinds.Phone.LABEL,
                ContactsContract.CommonDataKinds.Phone.LOOKUP_KEY,
                ContactsContract.CommonDataKinds.Phone.STARRED,
                ContactsContract.CommonDataKinds.Phone.PINNED,
            )
        val phoneUri = ContactsContract.CommonDataKinds.Phone.CONTENT_URI
        // A fixed order, so which copy of a duplicated number is read first does not vary.
        val order = "${ContactsContract.CommonDataKinds.Phone.CONTACT_ID} ASC, ${ContactsContract.Data._ID} ASC"
        resolver.query(phoneUri, projection, null, null, order)?.use { cursor ->
            while (cursor.moveToNext()) {
                val id = cursor.getLong(0)
                val number = cursor.getString(2).orEmpty()
                if (number.isBlank()) continue
                details[id] =
                    Details(
                        name = cursor.getString(1).orEmpty(),
                        key = cursor.getString(5).orEmpty(),
                        starred = cursor.getInt(6) != 0,
                        pinned = cursor.getInt(7),
                    )
                val kind =
                    ContactsContract.CommonDataKinds.Phone
                        .getTypeLabel(resources, cursor.getInt(3), cursor.getString(4))
                        .toString()
                        .lowercase(Locale.getDefault())
                numbers.getOrPut(id) { mutableListOf() }.add(ContactNumber(number, kind))
            }
        }
        return numbers.map { (id, list) ->
            val detail = details[id] ?: Details()
            ContactEntry(
                displayName = detail.name,
                nicknames = nicknames[id].orEmpty(),
                numbers = list,
                key = detail.key,
                starred = detail.starred,
                pinned = detail.pinned,
                namedInRelation = ContactResolver.foldName(detail.name).let { it.isNotEmpty() && it in relationNames },
            )
        }
    }

    private data class Details(
        val name: String = "",
        val key: String = "",
        val starred: Boolean = false,
        val pinned: Int = 0,
    )

    /**
     * The non-blank names in every data row of [mimeType], by contact. Nickname and relation rows
     * both keep their name in `DATA1`.
     */
    private fun dataNames(mimeType: String): Map<Long, List<String>> {
        val found = mutableMapOf<Long, MutableList<String>>()
        resolver.query(
            ContactsContract.Data.CONTENT_URI,
            arrayOf(ContactsContract.Data.CONTACT_ID, ContactsContract.Data.DATA1),
            "${ContactsContract.Data.MIMETYPE} = ?",
            arrayOf(mimeType),
            null,
        )?.use { cursor ->
            while (cursor.moveToNext()) {
                val name = cursor.getString(1).orEmpty()
                if (name.isNotBlank()) found.getOrPut(cursor.getLong(0)) { mutableListOf() }.add(name)
            }
        }
        return found
    }
}

/** The recipient of a text or call after the contact book has had its say. */
internal sealed interface Recipient {
    /**
     * A number to use, and how to name it to the owner.
     *
     * Arguments:
     *     number: The normalized dialable number.
     *     label: The owner-facing name, such as `Mom (mobile)`, or the number itself.
     */
    data class Resolved(val number: String, val label: String) : Recipient

    /** The recipient cannot be used; [failure] is the result to give the model. */
    data class Rejected(val failure: ToolOutcome.Failed) : Recipient
}

/**
 * Resolves a tool's `to` argument for the executors that take a recipient, and words every way
 * it can fail so the model can recover: an unknown name is `bad_arguments`, a name that fits
 * several numbers is `ambiguous` (the message lists them so the model can ask which), and a name
 * with no contacts access is `permission_missing`. A number never needs contacts access.
 *
 * Arguments:
 *     contacts: The resolver over the contact book.
 *     permissions: Used to check `READ_CONTACTS` before the book is touched.
 *     onContactsNeeded: Called when a name could not be looked up for want of `READ_CONTACTS`, so
 *         the app can ask the owner to allow it (see [ContactsAccessRequests]).
 */
internal class RecipientResolver(
    private val contacts: ContactResolver,
    private val permissions: RuntimePermissionState,
    private val onContactsNeeded: () -> Unit = ContactsAccessRequests::raise,
) {
    /**
     * Resolve [to]. A name reads the contact book, so this switches to the IO dispatcher.
     *
     * Arguments:
     *     to: A phone number or a contact name.
     */
    suspend fun resolve(to: String): Recipient {
        if (!ContactResolver.looksLikeNumber(to) && !permissions.isGranted(READ_CONTACTS_PERMISSION)) {
            onContactsNeeded()
            return reject(
                "permission_missing",
                "I can't look up \"$to\" because contacts access is off. sotto is asking the owner to " +
                    "allow it (it is also on the Tools screen). Ask for the phone number, or try again once they have.",
            )
        }
        return when (val resolution = withContext(Dispatchers.IO) { contacts.resolve(to) }) {
            is ContactResolution.Number -> Recipient.Resolved(resolution.e164, resolution.label)
            is ContactResolution.NotFound -> reject("bad_arguments", notFoundMessage(to))
            is ContactResolution.Ambiguous -> reject("ambiguous", ambiguousMessage(to, resolution))
        }
    }

    /**
     * The [ToolPreparation] for a tool whose arguments carry a `to`: the name replaced by its
     * number, and the recipient named for the confirmation card. Arguments with no usable `to`
     * pass through, since [DeviceToolExecutor.execute] words that failure itself.
     *
     * Arguments:
     *     arguments: The invocation's arguments.
     */
    suspend fun prepare(arguments: JsonElement): ToolPreparation {
        val obj = ToolArguments.asObject(arguments)
        val to = obj?.let { with(ToolArguments) { it.string("to") } }
        if (obj == null || to == null) return ToolPreparation.Ready(arguments)
        return when (val recipient = resolve(to)) {
            is Recipient.Rejected -> ToolPreparation.Rejected(recipient.failure)
            is Recipient.Resolved -> {
                val resolved = JsonObject(obj + ("to" to JsonPrimitive(recipient.number)))
                ToolPreparation.Ready(resolved, recipient.describe())
            }
        }
    }

    /**
     * Count a text or call to [number] that has just run toward [history], when the number
     * belongs to exactly one contact (issue #450). Best-effort: it needs contacts access, and a
     * failure here never changes the outcome of the action that already ran.
     *
     * Arguments:
     *     number: The number the action reached.
     *     history: Where the use is counted.
     */
    suspend fun recordUse(
        number: String,
        history: ContactHistory,
    ) {
        if (history === ContactHistory.NONE || !permissions.isGranted(READ_CONTACTS_PERMISSION)) return
        try {
            withContext(Dispatchers.IO) { contacts.contactKeyFor(number)?.let(history::record) }
        } catch (failure: CancellationException) {
            throw failure
        } catch (
            @Suppress("TooGenericExceptionCaught") failure: Exception,
        ) {
            Log.w("SottoContacts", "could not count a contact use", failure)
        }
    }

    // Contact Scopes (GrapheneOS) can share only some contacts with sotto, and an unshared one reads as absent.
    private fun notFoundMessage(to: String) =
        "I couldn't find \"$to\" in your contacts. If only some contacts are shared with sotto, " +
            "that one may not be shared."

    private fun Recipient.Resolved.describe(): String = if (label == number) number else "$label $number"

    private fun reject(
        code: String,
        message: String,
    ): Recipient.Rejected = Recipient.Rejected(ToolOutcome.Failed(code, PhoneNumberMask.mask(message)))

    private fun ambiguousMessage(
        to: String,
        ambiguous: ContactResolution.Ambiguous,
    ): String {
        val choices = ambiguous.choices
        return when {
            // Naming a dozen contacts to the model would hand it a slice of the address book to
            // answer one question. Ask for a fuller name instead.
            choices.size > MAX_CHOICES && !ambiguous.singleContact ->
                "\"$to\" matches too many contacts to list. Ask the owner for a more specific name."
            choices.size > MAX_CHOICES ->
                "\"$to\" has too many numbers to list. Ask the owner which kind (mobile, home, work)."
            else ->
                "\"$to\" fits more than one number: ${choices.joinToString(", ") { "\"$it\"" }}. " +
                    "Ask which one, then call again with that choice as written."
        }
    }

    companion object {
        /** The runtime permission contact names are resolved under. */
        const val READ_CONTACTS_PERMISSION: String = Manifest.permission.READ_CONTACTS

        /** The most choices named in one message; more than this is "too many", with no names. */
        private const val MAX_CHOICES = 5
    }
}

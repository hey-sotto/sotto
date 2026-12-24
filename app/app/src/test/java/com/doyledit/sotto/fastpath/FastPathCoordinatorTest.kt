// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.fastpath

import com.doyledit.sotto.diagnostics.DiagnosticsText
import com.doyledit.sotto.diagnostics.DiagnosticsWords
import com.doyledit.sotto.diagnostics.FastPathEvent
import com.doyledit.sotto.diagnostics.FastPathIntent
import com.doyledit.sotto.diagnostics.FastPathOutcome
import com.doyledit.sotto.diagnostics.FastPathStep
import com.doyledit.sotto.diagnostics.RecordingDiagnosticsLog
import com.doyledit.sotto.tools.ToolOutcome
import kotlinx.coroutines.test.runTest
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.JsonPrimitive
import kotlinx.serialization.json.buildJsonObject
import kotlinx.serialization.json.put
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** The fast path's decision and execution, over a fake phone (no Android types). */
class FastPathCoordinatorTest {
    private val host = FakeFastPathHost()
    private val log = RecordingDiagnosticsLog()
    private var clock = 1_000L
    private val coordinator =
        FastPathCoordinator(
            FastPathFixture.matcher,
            FastPathFixture.replies,
            host,
            log,
            wallClock = { 5_000L },
            monotonic = { clock.also { clock += 7 } },
        )
    private val idle =
        FastPathScene(streaming = false, loadingChat = false, projectId = null, defaultProjectId = "p-default")

    private fun events() = log.events.filterIsInstance<FastPathEvent>()

    @Test
    fun a_timer_runs_once_on_the_tool_and_is_answered_from_the_template() =
        runTest {
            val plan = requireNotNull(coordinator.plan("set a timer for five minutes", idle))
            val reply = coordinator.run(plan)

            assertEquals("Timer set for five minutes.", reply.text)
            assertTrue(reply.speak)
            val expected = JsonObject(mapOf("duration_seconds" to JsonPrimitive(300)))
            assertEquals(listOf("set_timer" to expected), host.executed)
        }

    @Test
    fun a_reply_reports_the_tool_it_ran_for_the_mac_record() =
        runTest {
            val ok = coordinator.run(requireNotNull(coordinator.plan("set a timer for five minutes", idle)))
            assertEquals(
                FastPathToolRun("set_timer", "ok", JsonObject(mapOf("duration_seconds" to JsonPrimitive(300))), null),
                ok.tool,
            )

            host.outcome = ToolOutcome.Failed("no_session", "No active media session.")
            val failed = coordinator.run(requireNotNull(coordinator.plan("pause", idle)))
            val pause = JsonObject(mapOf("action" to JsonPrimitive("pause")))
            assertEquals(FastPathToolRun("media_control", "error", pause, "no_session"), failed.tool)

            host.outcome = ToolOutcome.Unavailable("permission_missing")
            val unavailable = coordinator.run(requireNotNull(coordinator.plan("turn on the flashlight", idle)))
            assertEquals("unavailable", unavailable.tool?.status)
            assertEquals("permission_missing", unavailable.tool?.errorCode)
        }

    @Test
    fun the_time_reports_no_tool() =
        runTest {
            val reply = coordinator.run(requireNotNull(coordinator.plan("what time is it", idle)))
            assertNull(reply.tool)
        }

    @Test
    fun the_time_needs_no_tool_and_skips_every_tool_check() =
        runTest {
            host.block = FastPathStep.TOOL_OFF
            host.ready = false

            val plan = requireNotNull(coordinator.plan("what time is it", idle))
            val reply = coordinator.run(plan)

            assertEquals("It's 9:00 AM.", reply.text)
            assertTrue(host.blockQueries.isEmpty() && host.prepared.isEmpty() && host.executed.isEmpty())
        }

    @Test
    fun battery_reads_the_level_from_the_tool_output() =
        runTest {
            host.outcome =
                ToolOutcome.Ok(
                    buildJsonObject {
                        put("level_percent", 64)
                        put("charging", true)
                    },
                )

            val reply = coordinator.run(requireNotNull(coordinator.plan("what's my battery", idle)))

            assertEquals("Battery is at 64 percent and charging.", reply.text)
        }

    @Test
    fun a_media_key_succeeds_with_an_earcon_and_no_speech_but_keeps_its_text() =
        runTest {
            val reply = coordinator.run(requireNotNull(coordinator.plan("pause", idle)))

            assertEquals("Paused.", reply.text)
            assertFalse(reply.speak)
            assertEquals(1, host.earcons)
        }

    @Test
    fun a_failed_media_key_is_spoken_from_the_failure_template() =
        runTest {
            host.outcome = ToolOutcome.Failed("no_session", "No active media session.")

            val reply = coordinator.run(requireNotNull(coordinator.plan("pause", idle)))

            assertEquals("I couldn't pause that.", reply.text)
            assertTrue(reply.speak)
            assertEquals(0, host.earcons)
        }

    @Test
    fun an_unavailable_result_is_answered_from_the_failure_template_after_one_attempt() =
        runTest {
            host.outcome = ToolOutcome.Unavailable("permission_missing")

            val reply = coordinator.run(requireNotNull(coordinator.plan("turn on the flashlight", idle)))

            assertEquals("I couldn't change the flashlight.", reply.text)
            assertEquals(1, host.executed.size)
            assertEquals(FastPathOutcome.FAILED, events().single().outcome)
        }

    @Test
    fun a_request_the_matcher_does_not_know_writes_nothing_and_touches_nothing() =
        runTest {
            assertNull(coordinator.plan("don't set a timer for five minutes", idle))

            assertTrue(events().isEmpty() && host.blockQueries.isEmpty() && host.prepared.isEmpty())
        }

    @Test
    fun the_contact_book_is_read_only_for_a_request_that_already_matched() =
        runTest {
            coordinator.plan("tell me a joke", idle)
            coordinator.plan("don't set a timer for five minutes", idle)
            assertEquals(0, host.contactReads)

            coordinator.plan("set a timer for five minutes", idle)
            assertEquals(1, host.contactReads)
        }

    @Test
    fun a_data_file_that_cannot_be_read_sends_everything_to_the_mac_instead_of_failing_the_turn() =
        runTest {
            val broken =
                FastPathCoordinator(
                    lazy<FastPathMatcher> { error("fast-path.json is unreadable") },
                    lazy { FastPathFixture.replies },
                    host,
                )

            assertNull(broken.plan("set a timer for five minutes", idle))
        }

    @Test
    fun the_settings_toggle_off_turns_the_matcher_off() =
        runTest {
            host.on = false

            assertNull(coordinator.plan("set a timer for five minutes", idle))
            assertTrue(events().isEmpty())
        }

    @Test
    fun an_unpaired_phone_declines() = declines(FastPathStep.PAIRED) { host.isPaired = false }

    @Test
    fun a_turn_already_streaming_declines() = declines(FastPathStep.BUSY, idle.copy(streaming = true))

    @Test
    fun a_chat_still_loading_declines() = declines(FastPathStep.BUSY, idle.copy(loadingChat = true))

    @Test
    fun a_binding_to_another_project_declines() = declines(FastPathStep.PROJECT, idle.copy(projectId = "p-work"))

    @Test
    fun a_binding_to_the_default_project_is_allowed_and_resolves_the_mirror_scope_to_it() =
        runTest {
            requireNotNull(coordinator.plan("set a timer for five minutes", idle.copy(projectId = "p-default")))
            assertEquals(listOf("set_timer" to "p-default"), host.blockQueries)
        }

    @Test
    fun an_unbound_conversation_resolves_the_mirror_scope_to_the_default_project() =
        runTest {
            requireNotNull(coordinator.plan("set a timer for five minutes", idle))
            assertEquals(listOf("set_timer" to "p-default"), host.blockQueries)
        }

    @Test
    fun a_project_binding_with_no_known_default_project_declines() =
        declines(FastPathStep.PROJECT, idle.copy(projectId = "p-work", defaultProjectId = null))

    @Test
    fun each_tool_check_that_blocks_declines_with_its_own_step() {
        for (step in listOf(
            FastPathStep.TOOL_OFF,
            FastPathStep.CONFIRM_ALWAYS,
            FastPathStep.CAPABILITY,
            FastPathStep.HIGH_RISK,
            FastPathStep.SYNCED_TOGGLE,
        )) {
            declines(step) { host.block = step }
        }
    }

    @Test
    fun an_executor_that_is_not_ready_declines() = declines(FastPathStep.NOT_READY) { host.ready = false }

    @Test
    fun a_contact_name_word_declines_at_the_matcher() =
        runTest {
            host.contacts = FastPathFixture.matcher.contactWords(listOf("Mom"))

            assertNull(coordinator.plan("set a timer for mom", idle))
        }

    @Test
    fun a_contact_veto_logs_the_intent_and_the_contact_step_with_no_word() =
        runTest {
            host.contacts = FastPathFixture.matcher.contactWords(listOf("Minutes"))

            assertNull(coordinator.plan("set a timer for five minutes", idle))

            assertEquals(
                listOf(FastPathEvent(5_000L, FastPathIntent.TIMER, FastPathOutcome.DECLINED, FastPathStep.CONTACT, 7L)),
                events(),
            )
        }

    @Test
    fun a_dry_contact_veto_writes_nothing() =
        runTest {
            host.contacts = FastPathFixture.matcher.contactWords(listOf("Minutes"))

            assertNull(coordinator.plan("set a timer for five minutes", idle, record = false))
            assertTrue(events().isEmpty())
        }

    @Test
    fun a_business_name_does_not_veto_a_quick_command() =
        runTest {
            host.contacts = FastPathFixture.matcher.contactWords(listOf("Happy Time Dental", "Mom"))

            val plan = coordinator.plan("what time is it", idle)

            assertTrue(plan != null)
            assertTrue(events().isEmpty())
        }

    @Test
    fun the_contact_event_and_the_export_hold_no_contact_name_or_utterance() =
        runTest {
            host.contacts = FastPathFixture.matcher.contactWords(listOf("Minutes Zebediah"))

            coordinator.plan("set a timer for five minutes", idle)

            val exported = DiagnosticsText.render(log.events)
            val spoken = events().joinToString { DiagnosticsWords.describe(it, spoken = true) }
            for (text in listOf(exported, spoken, events().toString())) {
                for (leak in listOf("zebediah", "minutes", "five")) {
                    assertFalse("$leak in $text", text.contains(leak, ignoreCase = true))
                }
            }
            assertFalse(exported.contains("set a timer for five minutes", ignoreCase = true))
        }

    @Test
    fun a_decline_runs_nothing_and_logs_the_intent_and_step_only() =
        runTest {
            host.block = FastPathStep.TOOL_OFF

            assertNull(coordinator.plan("set a timer for five minutes", idle))

            assertEquals(
                listOf(
                    FastPathEvent(5_000L, FastPathIntent.TIMER, FastPathOutcome.DECLINED, FastPathStep.TOOL_OFF, 7L),
                ),
                events(),
            )
            assertTrue(host.executed.isEmpty())
        }

    @Test
    fun a_handled_request_logs_its_intent_and_duration() =
        runTest {
            coordinator.run(requireNotNull(coordinator.plan("pause", idle)))

            val event = events().single()
            assertEquals(FastPathIntent.PAUSE, event.intent)
            assertEquals(FastPathOutcome.HANDLED, event.outcome)
            assertNull(event.step)
        }

    @Test
    fun a_dry_check_logs_nothing() =
        runTest {
            host.block = FastPathStep.TOOL_OFF

            assertNull(coordinator.plan("set a timer for five minutes", idle, record = false))
            assertTrue(events().isEmpty())
        }

    private fun declines(
        step: FastPathStep,
        scene: FastPathScene = idle,
        setup: () -> Unit = {},
    ) = runTest {
        setup()
        val before = log.events.size

        assertNull(coordinator.plan("set a timer for five minutes", scene))

        assertEquals(step, events().last().step)
        assertEquals(FastPathOutcome.DECLINED, events().last().outcome)
        assertTrue(host.executed.isEmpty())
        assertTrue(log.events.size > before)
        host.block = null
        host.ready = true
        host.isPaired = true
        log.events.clear()
    }
}

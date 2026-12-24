// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.diagnostics

import com.doyledit.sotto.voice.macstt.EncoderReason
import com.doyledit.sotto.voice.macstt.UploadCodec
import com.doyledit.sotto.voice.macstt.UploadOutcome
import kotlinx.serialization.json.Json
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** A Mac upload reads as plain words on screen, one line in the export, and holds no free text. */
class DiagnosticsMacUploadTextTest {
    private val sent =
        MacUploadEvent(
            atMillis = 0L,
            encoder = UploadCodec.OPUS,
            encoderReason = EncoderReason.OK,
            bytes = 4_200L,
            durationBucket = DurationBucket.FROM_1_TO_3_S,
            outcome = UploadOutcome.OK,
            setupMillis = 20L,
            writeMillis = 1_500L,
            responseMillis = 31L,
            waitMillis = 300L,
            chunks = 12,
        )
    private val failed =
        sent.copy(
            encoder = UploadCodec.PCM16,
            encoderReason = EncoderReason.ENCODER_FAILED,
            outcome = UploadOutcome.FAILED_ENCODER_ERROR,
            writeMillis = null,
            responseMillis = null,
            waitMillis = null,
        )

    @Test
    fun the_export_line_has_numbers_and_enum_names_only() {
        val text = DiagnosticsText.render(listOf(sent, failed))

        assertEquals(
            "1970-01-01T00:00:00Z mac_upload encoder=OPUS reason=OK bytes=4200 audio=FROM_1_TO_3_S outcome=OK " +
                "setupMs=20 writeMs=1500 responseMs=31 waitMs=300 chunks=12\n" +
                "1970-01-01T00:00:00Z mac_upload encoder=PCM16 reason=ENCODER_FAILED bytes=4200 " +
                "audio=FROM_1_TO_3_S outcome=FAILED_ENCODER_ERROR setupMs=20 writeMs=- " +
                "responseMs=- waitMs=- chunks=12\n",
            text,
        )
    }

    @Test
    fun the_screen_text_says_what_happened_and_skips_stages_never_reached() {
        val ok = DiagnosticsWords.describe(sent, spoken = false)
        val bad = DiagnosticsWords.describe(failed, spoken = true)

        assertTrue(ok, ok.contains("opus", ignoreCase = true))
        assertTrue(ok, ok.contains("20 ms"))
        assertTrue(bad, bad.contains("encoder", ignoreCase = true))
        assertFalse(bad, bad.contains("wait", ignoreCase = true))
    }

    @Test
    fun the_json_line_holds_no_string_value_besides_the_enum_names() {
        val json = Json.encodeToString(DiagnosticsEvent.serializer(), sent)

        assertTrue(json, json.contains("\"type\":\"mac_upload\""))
        assertTrue(json, json.contains("\"encoder\":\"OPUS\""))
        assertTrue(json, json.contains("\"outcome\":\"OK\""))
    }

    @Test
    fun the_duration_bucket_edges() {
        assertEquals(DurationBucket.UNDER_1_S, DurationBucket.of(999))
        assertEquals(DurationBucket.FROM_1_TO_3_S, DurationBucket.of(1_000))
        assertEquals(DurationBucket.FROM_3_TO_10_S, DurationBucket.of(3_000))
        assertEquals(DurationBucket.OVER_10_S, DurationBucket.of(10_000))
    }
}

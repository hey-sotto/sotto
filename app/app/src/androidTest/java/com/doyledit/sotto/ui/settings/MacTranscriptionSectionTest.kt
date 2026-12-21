// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.width
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertHasClickAction
import androidx.compose.ui.test.assertHeightIsAtLeast
import androidx.compose.ui.test.assertIsOff
import androidx.compose.ui.test.assertIsOn
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import com.doyledit.sotto.ui.theme.SottoTheme
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test

/** Instrumented only: the semantics of the Mac speech recognition section. */
class MacTranscriptionSectionTest {
    @get:Rule
    val rule = createComposeRule()

    private fun show(
        initial: SettingsUiState = SettingsUiState(),
        fontScale: Float = 1f,
        onAck: () -> Unit = {},
    ) {
        rule.setContent {
            var state by remember { mutableStateOf(initial) }
            SottoTheme {
                androidx.compose.runtime.CompositionLocalProvider(
                    LocalDensity provides Density(LocalDensity.current.density, fontScale),
                ) {
                    Column(Modifier.width(360.dp)) {
                        MacTranscriptionSection(
                            state = state,
                            onToggle = { state = state.copy(macTranscription = it) },
                            onAcknowledge = {
                                onAck()
                                state = state.copy(macNoticeVisible = false)
                            },
                        )
                    }
                }
            }
        }
    }

    private val switchRole = SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Switch)

    @Test
    fun theToggleIsOneSwitchNodeWithLabelAndState() {
        show()
        val node = rule.onNodeWithContentDescription(MacTranscriptionWords.toggleDescription(true))
        node.assert(switchRole).assertIsOn()
        node.performClick()
        rule.onNodeWithContentDescription(MacTranscriptionWords.toggleDescription(false))
            .assert(switchRole)
            .assertIsOff()
    }

    @Test
    fun gotItHidesTheNoticeAndLeavesTheToggle() {
        var acknowledged = false
        show(onAck = { acknowledged = true })
        rule.onNodeWithText(MacTranscriptionWords.NOTICE_BODY).assertExists()
        rule.onNodeWithContentDescription(MacTranscriptionWords.GOT_IT_DESCRIPTION)
            .assertHasClickAction()
            .assertHeightIsAtLeast(48.dp)
            .performClick()
        rule.onNodeWithText(MacTranscriptionWords.NOTICE_BODY).assertDoesNotExist()
        rule.onNodeWithContentDescription(MacTranscriptionWords.toggleDescription(true)).assertIsOn()
        assertTrue(acknowledged)
    }

    @Test
    fun noticeAndLabelWrapAtTheLargestFontScale() {
        show(fontScale = 2f)
        rule.onNode(hasText(MacTranscriptionWords.NOTICE_BODY)).assertExists()
        rule.onNode(hasContentDescription(MacTranscriptionWords.toggleDescription(true))).assertExists()
    }
}

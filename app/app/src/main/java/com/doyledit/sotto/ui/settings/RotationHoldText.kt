// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.settings

import com.doyledit.sotto.R
import com.doyledit.sotto.storekey.RotationOutcome
import com.doyledit.sotto.storekey.RotationStatus

/** The note for a held rotation: the backup when it is owed, else the Mac's old copy; null when not held. */
internal fun holdTextRes(status: RotationStatus): Int? =
    when {
        status.backupOwed -> R.string.rotation_back_up_first
        status.confirmOwed -> R.string.rotation_confirm_first
        else -> null
    }

/** The outcome line for a refused rotation: the same two holds as [holdTextRes], else null. */
internal fun holdOutcomeTextRes(outcome: RotationOutcome): Int? =
    when (outcome) {
        RotationOutcome.BackupOwed -> R.string.rotation_back_up_first
        RotationOutcome.ConfirmOwed -> R.string.rotation_confirm_first
        else -> null
    }

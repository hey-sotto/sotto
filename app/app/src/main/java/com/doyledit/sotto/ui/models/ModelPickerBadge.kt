// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.ui.models

import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.wrapContentWidth
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.ModalBottomSheet
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.rememberModalBottomSheetState
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import androidx.lifecycle.viewmodel.compose.viewModel
import com.doyledit.sotto.models.ModelPickerIntent
import com.doyledit.sotto.models.ModelPickerViewModel

/**
 * The top bar's model badge (issue #226): it shows the active model (or "Auto" when the
 * fast/quality tier routing is on) and opens the [ModelPickerSheet] on tap.
 *
 * This replaces the static `26B` label. The catalog is fetched once when the badge first
 * composes, so the chip reports the Mac's real pin instead of claiming "Auto" until the user
 * happens to open the sheet, and again on each open so the list and residency are fresh.
 */
@OptIn(ExperimentalMaterial3Api::class)
@Composable
fun ModelPickerBadge(
    modifier: Modifier = Modifier,
    viewModel: ModelPickerViewModel =
        viewModel(factory = ModelPickerViewModel.transportFactory(LocalContext.current)),
) {
    val state by viewModel.state.collectAsStateWithLifecycle()
    var open by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) { viewModel.onIntent(ModelPickerIntent.Load) }
    LaunchedEffect(open) {
        if (open) viewModel.onIntent(ModelPickerIntent.Load)
    }
    Surface(
        onClick = { open = true },
        color = MaterialTheme.colorScheme.secondaryContainer,
        shape = RoundedCornerShape(12.dp),
        modifier = modifier.padding(end = 12.dp).wrapContentWidth(),
    ) {
        Text(
            state.activeLabel,
            color = MaterialTheme.colorScheme.secondary,
            style = MaterialTheme.typography.labelLarge,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(horizontal = 10.dp, vertical = 4.dp),
        )
    }
    if (open) {
        ModalBottomSheet(
            onDismissRequest = { open = false },
            sheetState = rememberModalBottomSheetState(),
        ) {
            ModelPickerSheet(state = state, onIntent = viewModel::onIntent)
        }
    }
}

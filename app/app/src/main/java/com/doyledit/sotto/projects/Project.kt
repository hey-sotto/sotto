// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

package com.doyledit.sotto.projects

/**
 * A project groups conversations under shared instructions, mirroring the Project
 * resource of docs/specs/data-and-rest.md section 3.1. Only the fields the client
 * needs to name a project and scope its history are modelled here; the server owns
 * the id and the timestamp, and tool overrides land with the settings work (issue
 * #32). A `null` selection, rather than a `Project` value, represents the
 * project-less "Recent" bucket from the design doc.
 */
data class Project(
    val id: String,
    val name: String,
    val instructions: String? = null,
)

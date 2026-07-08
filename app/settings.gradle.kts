// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

pluginManagement {
    repositories {
        google {
            content {
                includeGroupByRegex("com\\.android.*")
                includeGroupByRegex("com\\.google.*")
                includeGroupByRegex("androidx.*")
            }
        }
        mavenCentral()
        gradlePluginPortal()
    }
}

dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
        // The sherpa-onnx Android AAR (on-device STT/punctuation/TTS) is not published to
        // Maven Central, so it is staged into app/libs by scripts/fetch-sherpa-models.sh and
        // resolved from there. FAIL_ON_PROJECT_REPOS requires it be declared here, not in the
        // module. The path is relative to this settings file (the app/ Gradle root).
        flatDir { dirs("app/libs") }
    }
}

rootProject.name = "SOTTO"
include(":app")

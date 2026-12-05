// SPDX-License-Identifier: AGPL-3.0-only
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

// The on-device speech models (about 590 MB) exceed the Play base module limit, so a bundle
// build moves them into the install-time asset pack :modelpack (app/CLAUDE.md, "Play bundle").
// An APK build keeps them in the base assets, because an APK has no asset packs. A bundle task
// on the command line turns the pack on; -Psotto.modelAssetPack=true or =false overrides it.
val wantsModelPack =
    providers.gradleProperty("sotto.modelAssetPack").map { it.toBoolean() }.getOrElse(
        gradle.startParameter.taskNames.any { it.substringAfterLast(':').startsWith("bundle") },
    )
gradle.extra["sotto.modelAssetPack"] = wantsModelPack
if (wantsModelPack) {
    include(":modelpack")
}

// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

// Install-time asset pack that carries the large on-device speech models for a Play bundle.
// The files stay in app/app/src/main/assets (where the fetch scripts put them, and where an APK
// build reads them); this module copies them into its own gitignored src/main/assets before the
// bundle is built. Install-time packs are served as split APKs and read through the ordinary
// AssetManager, so no app code changes.
plugins {
    id("com.android.asset-pack")
}

assetPack {
    packName.set("sotto_models")
    dynamicDelivery {
        deliveryType.set("install-time")
    }
}

// Sync, not Copy: a model file removed or renamed upstream must not linger in the staged pack.
tasks.register<Sync>("stageModelPack") {
    from(rootProject.file("app/src/main/assets")) {
        include("stt-en/**", "tts-en/**", "punct-en/**", "case-en/**")
    }
    into(layout.projectDirectory.dir("src/main/assets"))
}

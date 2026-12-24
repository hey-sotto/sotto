// SPDX-License-Identifier: AGPL-3.0-only
// Copyright (C) 2026 SOTTO contributors

import org.jetbrains.kotlin.gradle.dsl.JvmTarget

// The single source of truth for the version is the top-level VERSION file (the release workflow
// owns it). Read it here so About reports the real version instead of a hardcoded one that drifts;
// versionCode is derived from the semver so it stays monotonic without a second thing to bump.
val versionFile = rootProject.file("../VERSION")
val projectVersionName = if (versionFile.exists()) versionFile.readText().trim() else "0.0.0"
val projectVersionParts = projectVersionName.split(".").map { it.toIntOrNull() ?: 0 }
val projectVersionCode =
    (projectVersionParts.getOrElse(0) { 0 } * 10000) +
        (projectVersionParts.getOrElse(1) { 0 } * 100) +
        projectVersionParts.getOrElse(2) { 0 }

plugins {
    alias(libs.plugins.android.application)
    alias(libs.plugins.kotlin.android)
    alias(libs.plugins.kotlin.compose)
    alias(libs.plugins.kotlin.serialization)
    alias(libs.plugins.ktlint)
    alias(libs.plugins.detekt)
}

android {
    namespace = "com.doyledit.sotto"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.doyledit.sotto"
        minSdk = 26
        targetSdk = 36
        versionCode = projectVersionCode
        versionName = projectVersionName
        testInstrumentationRunner = "androidx.test.runner.AndroidJUnitRunner"

        // The in-process iroh sidecar (cdylib) is built for arm64 only, and the two
        // trusted devices are arm64, so ship one ABI. This also drops the x86/x86_64/arm32
        // copies of the sherpa-onnx native libs that would otherwise bloat the APK.
        ndk {
            abiFilters += "arm64-v8a"
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro",
            )
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    buildFeatures {
        compose = true
    }

    // A bundle build ships the big speech models as the install-time asset pack :modelpack
    // (settings.gradle.kts) and leaves them out of the base module, which Play caps at 500 MB.
    if (gradle.extra["sotto.modelAssetPack"] == true) {
        assetPacks += ":modelpack"
        androidResources {
            ignoreAssetsPatterns += listOf("stt-en", "tts-en", "punct-en", "case-en")
        }
    }

    testOptions {
        // Let unmocked android.* calls (e.g. android.util.Log) return defaults in JVM unit
        // tests instead of throwing, so ViewModels can log without a Robolectric shadow.
        unitTests.isReturnDefaultValues = true
    }
}

// The fast-path data file (docs/specs/fast-path.json) is the one contract the phone matcher and
// the Mac's reply path both read. The app ships it as an asset; the unit tests read it as a
// resource, together with the held-out set when the lead adds one (never shipped in the app).
val fastPathAssets =
    tasks.register<Copy>("copyFastPathAssets") {
        from(rootProject.file("../docs/specs/fast-path.json"))
        into(layout.buildDirectory.dir("generated/fastpath/assets"))
    }
val fastPathTestResources =
    tasks.register<Copy>("copyFastPathTestResources") {
        from(rootProject.file("../docs/specs")) {
            include("fast-path.json", "fast-path-heldout.json")
        }
        into(layout.buildDirectory.dir("generated/fastpath/testResources"))
    }
android.sourceSets {
    getByName("main").assets.srcDir(fastPathAssets.map { it.destinationDir })
    getByName("test").resources.srcDir(fastPathTestResources.map { it.destinationDir })
}
if (gradle.extra["sotto.modelAssetPack"] == true) {
    // Stage the pack's files before any bundle task reads them.
    tasks.matching { it.name.startsWith("bundle") || it.name.startsWith("assetPack") }.configureEach {
        dependsOn(":modelpack:stageModelPack")
    }
}
// The pack decision is made from the command line before the task graph exists (settings.gradle.kts),
// so it can disagree with the tasks that actually run: `assembleRelease bundleRelease` together, an
// abbreviated `bR`, or -Psotto.modelAssetPack set the wrong way. Either mix ships a broken build (an
// APK without the speech models, or an over-limit base module), so refuse it on the real graph.
// Only the tasks AGP creates per variant count, so a custom task with a similar name cannot trip it.
val variantNames = mutableSetOf<String>()
androidComponents {
    onVariants { variant -> variantNames += variant.name.replaceFirstChar { it.uppercase() } }
}
gradle.taskGraph.whenReady {
    val appTasks = allTasks.filter { it.project.path == ":app" }.map { it.name }.toSet()
    val apkTasks = variantNames.flatMap { listOf("assemble$it", "package$it") }.filter { it in appTasks }
    val bundleTasks = variantNames.map { "bundle$it" }.filter { it in appTasks }
    val packOn = gradle.extra["sotto.modelAssetPack"] == true
    if (packOn && apkTasks.isNotEmpty()) {
        throw GradleException(
            "The model asset pack is on (a bundle task or -Psotto.modelAssetPack=true), but this build " +
                "also runs APK tasks ($apkTasks). An APK has no asset packs, so it would ship without the " +
                "speech models. Run bundleRelease and assembleRelease as separate Gradle invocations.",
        )
    }
    if (!packOn && bundleTasks.isNotEmpty()) {
        throw GradleException(
            "The model asset pack is off but this build runs bundle tasks ($bundleTasks). The ~620 MB of " +
                "speech models would stay in the base module, over Play's 500 MB limit. Spell the task " +
                "out (bundleRelease) or pass -Psotto.modelAssetPack=true.",
        )
    }
}
tasks.named("preBuild") {
    dependsOn(fastPathAssets, fastPathTestResources)
}

kotlin {
    compilerOptions {
        jvmTarget = JvmTarget.JVM_17
    }
}

dependencies {
    implementation(libs.androidx.core.ktx)
    implementation(libs.androidx.lifecycle.runtime.ktx)
    implementation(libs.androidx.lifecycle.runtime.compose)
    implementation(libs.androidx.lifecycle.viewmodel.ktx)
    implementation(libs.androidx.lifecycle.viewmodel.compose)
    implementation(libs.androidx.activity.compose)
    implementation(platform(libs.androidx.compose.bom))
    implementation(libs.androidx.ui)
    implementation(libs.androidx.ui.graphics)
    implementation(libs.androidx.ui.tooling.preview)
    implementation(libs.androidx.foundation)
    implementation(libs.androidx.material3)
    implementation(libs.androidx.material.icons.extended)
    implementation(libs.androidx.navigation.compose)
    implementation(libs.kotlinx.serialization.json)
    implementation(libs.kotlinx.coroutines.android)
    // Preferences DataStore backs the Tools-screen policy mirror (docs/specs/tools.md
    // section 4.1: the phone DataStore is a write-through cache of the Mac authority).
    implementation(libs.androidx.datastore.preferences)
    // CameraX plus the ZXing decoder back the pairing QR scan (transport spec 4.1: the
    // phone scans the Mac's ticket rather than the user retyping a 64-hex NodeId). ZXing
    // is a pure-JVM decoder with no Play Services dependency, which the GrapheneOS target
    // requires and which also lets the decode path be unit-tested off-device.
    implementation(libs.androidx.camera.core)
    implementation(libs.androidx.camera.camera2)
    implementation(libs.androidx.camera.lifecycle)
    implementation(libs.androidx.camera.view)
    implementation(libs.zxing.core)
    // On-device markdown rendering for assistant replies: GFM (tables, task lists), themed
    // to the app's fonts, with syntax highlighting and a copy button on code blocks.
    implementation(libs.markdown.renderer.m3)
    implementation(libs.markdown.renderer.code)
    // Shizuku: the client API and the provider that delivers the binder on app start, so the
    // elevated (no-root) tools can proxy privileged calls through a user-started ADB service
    // (docs/specs/tools.md section 6.2). The grant is always explicit and off by default.
    implementation(libs.shizuku.api)
    implementation(libs.shizuku.provider)
    // sherpa-onnx on-device speech (STT + punctuation + Kokoro TTS), staged into app/libs by
    // scripts/fetch-sherpa-models.sh and resolved via the flatDir repo in settings.gradle.kts.
    implementation(":sherpa-onnx-1.13.3@aar")
    // MediaPipe LLM Inference runs the Gemma 4 E4B edge model on the phone, so a turn is
    // still answered when the link to the Mac is down (docs/specs/agent-loop.md section 5).
    // The multi-gigabyte bundle is NOT packed here: it is installed into the app's files
    // dir (see EdgeModel), so this dependency only adds the runtime and its arm64 natives.
    implementation(libs.mediapipe.tasks.genai)
    // TensorFlow Lite runs the openWakeWord wake-word graph (melspectrogram -> speech
    // embedding -> the trained "Hey sotto" classifier), produced by the livekit-wakeword
    // pipeline (scripts/wakeword) and staged into assets/oww. A separate runtime from
    // sherpa's bundled onnxruntime, so the two coexist with no duplicate libonnxruntime.so
    // (issue #288).
    implementation(libs.tensorflow.lite)
    testImplementation(libs.junit)
    testImplementation(libs.kotlinx.coroutines.test)
    testImplementation(libs.turbine)
    androidTestImplementation(platform(libs.androidx.compose.bom))
    androidTestImplementation(libs.androidx.ui.test.junit4)
    androidTestImplementation(libs.androidx.test.espresso.core)
    androidTestImplementation(libs.androidx.test.runner)
    androidTestImplementation(libs.androidx.test.core)
    debugImplementation(libs.androidx.ui.tooling)
    debugImplementation(libs.androidx.ui.test.manifest)
}

detekt {
    buildUponDefaultConfig = true
    config.setFrom("$rootDir/config/detekt/detekt.yml")
}

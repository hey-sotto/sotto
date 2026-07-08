// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

//! The Android JNI bridge.
//!
//! iroh on Android reads system network state (DNS, connectivity) through the
//! app's JNI context, so the dial sidecar must run inside the app process rather
//! than as a standalone binary (transport spec section 2.6). The app loads this
//! `cdylib` and calls [`Java_com_doyledit_sotto_transport_SidecarBridge_nativeStart`]
//! once, passing its `Context`; the bridge initializes the ndk context and spawns a
//! tokio runtime that serves the dial control socket for the process lifetime.

use std::path::PathBuf;

use std::sync::Once;

use jni::objects::{JClass, JObject, JString};
use jni::sys::jint;
use jni::JNIEnv;

static LOGGING: Once = Once::new();

/// Route the sidecar's `tracing` output to Android logcat (tag `sotto-sidecar`), so
/// its logs are visible in the JNI path where `main()`'s subscriber never runs.
fn init_logging() {
    LOGGING.call_once(|| {
        use tracing_subscriber::layer::SubscriberExt;
        use tracing_subscriber::util::SubscriberInitExt;
        let writer = paranoid_android::AndroidLogMakeWriter::new("sotto-sidecar".to_owned());
        let _ = tracing_subscriber::registry()
            .with(tracing_subscriber::fmt::layer().with_writer(writer))
            .with(tracing_subscriber::EnvFilter::new(
                "info,iroh=debug,quinn=debug,iroh_quinn_udp=debug,netwatch=debug",
            ))
            .try_init();
    });
}

/// Start the dial sidecar in this process.
///
/// Returns 0 once the sidecar thread is spawned, or a small non-zero code if an
/// argument could not be read or the JVM handle could not be obtained.
///
/// # Safety
/// The JVM invokes this with a valid environment, a non-null app `Context`, and two
/// non-null strings. The app `Context` reference is promoted to a process-lifetime
/// global reference for iroh's use.
#[no_mangle]
pub extern "system" fn Java_com_doyledit_sotto_transport_SidecarBridge_nativeStart(
    mut env: JNIEnv,
    _class: JClass,
    context: JObject,
    socket_path: JString,
    state_dir: JString,
) -> jint {
    init_logging();

    let socket = match env.get_string(&socket_path) {
        Ok(value) => PathBuf::from(String::from(value)),
        Err(_) => return 1,
    };
    let state = match env.get_string(&state_dir) {
        Ok(value) => PathBuf::from(String::from(value)),
        Err(_) => return 2,
    };

    let Ok(vm) = env.get_java_vm() else {
        return 3;
    };
    let Ok(context_ref) = env.new_global_ref(&context) else {
        return 4;
    };
    // SAFETY: `vm` and the global `Context` reference are valid for the process; the
    // global ref is leaked below so it outlives every iroh access.
    unsafe {
        ndk_context::initialize_android_context(
            vm.get_java_vm_pointer().cast(),
            context_ref.as_raw().cast(),
        );
    }
    std::mem::forget(context_ref);

    // The JNI path has no tracing subscriber (main() never runs), so record the
    // outcome to a file the app dir exposes, for bring-up diagnosis.
    let status_file = state.join("sidecar.status");
    std::thread::spawn(move || {
        let outcome = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
            let runtime = tokio::runtime::Runtime::new().expect("tokio runtime");
            runtime.block_on(crate::serve_dial(socket, state))
        }));
        let message = match outcome {
            Ok(Ok(())) => "exited cleanly".to_string(),
            Ok(Err(error)) => format!("error: {error:#}"),
            Err(_) => "panicked".to_string(),
        };
        let _ = std::fs::write(&status_file, message);
    });
    0
}

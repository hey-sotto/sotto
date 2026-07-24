// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) 2026 SOTTO contributors

import Carbon.HIToolbox
import Foundation

/// The panic chord: Control-Option-Command-L. A deliberately awkward combination so the
/// store is never locked by a stray keypress, but one reachable without the pointer when
/// the Mac has to go dark right now (issue #313).
private let panicKeyCode = UInt32(kVK_ANSI_L)
private let panicModifiers = UInt32(controlKey | optionKey | cmdKey)

/// A system-wide hotkey that triggers the panic lock even when Sotto is not frontmost.
///
/// The lock is only useful under duress if it does not require finding a menu-bar item
/// first, so it is registered as a Carbon global hotkey (the one API that still fires when
/// another app has focus). A single instance owns the registration and the C event handler;
/// the `AppDelegate` owns that instance for the whole app lifetime, so the chord is live
/// from launch rather than only after the menu-bar panel is first opened.
final class GlobalHotKey {
    private var hotKeyRef: EventHotKeyRef?
    private var handlerRef: EventHandlerRef?
    private let action: () -> Void

    /// Registers the panic chord.
    ///
    /// - Parameter action: Run on the main thread whenever the chord is pressed.
    init(action: @escaping () -> Void) {
        self.action = action
        install()
    }

    deinit {
        if let hotKeyRef {
            UnregisterEventHotKey(hotKeyRef)
        }
        if let handlerRef {
            RemoveEventHandler(handlerRef)
        }
    }

    private func install() {
        var eventType = EventTypeSpec(
            eventClass: OSType(kEventClassKeyboard),
            eventKind: UInt32(kEventHotKeyPressed)
        )
        let selfPtr = Unmanaged.passUnretained(self).toOpaque()
        InstallEventHandler(
            GetApplicationEventTarget(),
            { _, _, userData -> OSStatus in
                guard let userData else {
                    return OSStatus(eventNotHandledErr)
                }
                let key = Unmanaged<GlobalHotKey>.fromOpaque(userData).takeUnretainedValue()
                // The Carbon handler can fire off the main thread; the action drives UI and
                // an async lock, so hop to the main actor before running it. Capture the
                // action value (not the object) so nothing non-Sendable crosses the hop.
                let action = key.action
                DispatchQueue.main.async { action() }
                return noErr
            },
            1,
            &eventType,
            selfPtr,
            &handlerRef
        )

        let hotKeyID = EventHotKeyID(signature: OSType(0x534F_5454), id: 1) // 'SOTT'
        RegisterEventHotKey(
            panicKeyCode,
            panicModifiers,
            hotKeyID,
            GetApplicationEventTarget(),
            0,
            &hotKeyRef
        )
    }
}

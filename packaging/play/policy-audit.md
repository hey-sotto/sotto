# Google Play policy audit

Audited against the merged release manifest of version 0.41.1 (`./gradlew :app:processReleaseMainManifest`,
file `app/app/build/intermediates/merged_manifests/release/processReleaseManifest/AndroidManifest.xml`)
and the policy pages as fetched on 2026-12-04. Policy pages change; re-read the linked page before you
submit a declaration. Nothing here changes app behavior. Every fix is a proposal.

The manifest has no `<queries>` block, no `QUERY_ALL_PACKAGES`, no accessibility service, no location
permission, no exact-alarm permission, and no `READ_SMS`, `RECEIVE_SMS`, `READ_CALL_LOG` or
`PROCESS_OUTGOING_CALLS`. Those policy areas do not apply.

## Likely to be rejected or questioned, most serious first

### 1. Bundle size: the base module would exceed 500 MB (fixed in this PR)

Policy: [Google Play maximum size limits](https://support.google.com/googleplay/android-developer/answer/9859372)
caps the base module at 500 MB compressed download size, an install-time asset pack at 1.5 GB, and the
total at 4 GB. The on-device speech models are about 590 MB and do not compress, so the first bundle
(596 MB) put all of it in the base module.

Fix, already in the Gradle build: a bundle build moves `stt-en`, `tts-en`, `punct-en` and `case-en`
into the install-time asset pack `sotto_models` (`app/modelpack`). The base module is about 170 MB uncompressed (code, native libraries,
wake-word models) and the pack about 620 MB. The pack is read through the normal `AssetManager`, so no app code changes.
The direct APK build is unaffected. Not verified on a device (bundletool is not installed here): install
the closed-test build once and confirm the speech models load before you invite testers.

### 2. `SEND_SMS` is allowed only while Sotto is the default Assistant, and the code does not check

Policy: [Use of SMS or Call Log permission groups](https://support.google.com/googleplay/android-developer/answer/10208820).
Confirmed from the page: the SMS and Call Log permissions are restricted, and an app must remove them
unless it is "actively registered as the default SMS, Phone, or Assistant handler" before it prompts for
them. The default Assistant counts as a permitted use, not an exception, when the feature is core. If
the app stops being the default it must stop using the permission. The page also recommends the SMS
intent, which needs no permission, for apps that only start a text.

Gap: `SmsToolExecutor` calls `SmsManager.sendTextMessage` and the Tools screen requests `SEND_SMS` when
the user enables the tool. Nothing in `tools/` reads `RoleManager.ROLE_ASSISTANT` first, so a user who has
not made Sotto the Assistant can still be prompted. That is the likeliest declaration rejection.

Console form: App content > Sensitive app permissions > SMS and Call Log. Pick "Default Assistant handler"
and `SEND_SMS`.

Proposed fix, either one:
- Offer and request `SEND_SMS` only while `AssistantRole` reports the role held, and stop sending
  (back to the Tools screen with a clear message) when it is lost.
- Or drop the permission from the Play build and hand the text to the messaging app with `ACTION_SENDTO`
  and `smsto:`, so the user taps send. This loses hands-free texting but removes the declaration.

### 3. `READ_CONTACTS` and the January 27, 2027 contacts restriction

Policy: [Permissions and APIs that Access Sensitive Information](https://support.google.com/googleplay/android-developer/answer/9888170).
The page says broad contacts access is being restricted from January 27, 2027, and that apps which do
not need it for core functionality should use the Android Contact Picker.

Why Sotto still needs it: a spoken "text Mom" cannot go through a picker. The app resolves the name on the
phone and never sends a number to the Mac. The risk is a reviewer deciding the voice flow is not core.
Keep the justification below, make sure the permission is requested only when the text or call tool is
enabled (it is), and be ready to show the flow on video. If it is refused, the fallback is a
picker-based confirmation step, which is a behavior change.

### 4. No privacy policy link inside the app

Policy: [User Data](https://support.google.com/googleplay/android-developer/answer/10144311) requires
the policy link in the Console field and also "accessible from inside the app".
The policy page now exists (`docs/privacy.html`, `https://sotto.doyled-it.com/privacy.html`), but no
screen links to it. Settings > About shows only the version.

Proposed fix: one row in `AboutSection` that opens the URL. Small, no permission needed. Do this before
the production application. The closed test does not require it, but a reviewer can ask.

### 5. Foreground service declarations (`specialUse` and `microphone`)

Policy: [Foreground service requirements](https://support.google.com/googleplay/android-developer/answer/13392821)
and [the Android service types page](https://developer.android.com/develop/background-work/services/fgs/service-types).
Apps targeting Android 14 or later declare every foreground service type under App content, with a feature
description, the impact if the task is interrupted, and a video that shows the user steps that trigger it.
The page says `specialUse` may be declared "only in limited scenarios" and is reviewed.

- `ToolLoopService` (`specialUse`): keeps the encrypted link to the user's own Mac open so the Mac can run
  phone-side tools while the app is in the background. A standing, always-on link is the part a reviewer may
  question, since it is not started by a visible user action each time. Mitigations already in the code:
  it uses the manifest property text below, handles `onTimeout`, and shows a notification.
- `WakeWordService` (`microphone`): the page names voice assistant commands as a covered use. Off by
  default, started only when the user turns the wake word on, and the video must show the user doing that.
  Android 14 and later refuse a microphone foreground service from a boot receiver. `WakeWordReArmReceiver`
  already handles it by posting a tap-to-resume notification on those versions, so no violation.

Console form: App content > Foreground services. Draft answers are in the table at the end.

### 6. Reviewers cannot see the core function without a Mac

Play's App access form asks for credentials or steps so a reviewer can use every feature. Sotto needs a
paired Mac with a model. Provide a screen recording of a full turn, the pairing steps, and a plain statement
that the app is a client for the user's own computer. Without it, expect a "could not test your app"
rejection at production review. The closed test is not blocked by this. The README has the text.

### 7. AI-generated content policy

Policy: [AI-Generated Content](https://support.google.com/googleplay/android-developer/answer/14094294).
The page covers apps where a text chatbot is a central feature and makes the developer responsible for
preventing offensive output under the Inappropriate Content, child safety and deceptive behavior
policies. The text fetched does not describe an in-app reporting requirement. Sotto runs a model the user
chooses on their own Mac, so the developer does not control the output. Answer the content rating and
Console questionnaires as "AI chatbot, user-selected local model". As a low-cost hedge, a "report this
reply" action would help; it is not required by the text I read.

### 8. Shizuku

No Play policy page names Shizuku. The manifest carries the Shizuku provider and
`moe.shizuku.manager.permission.API_V23`. Both do nothing until the user installs Shizuku and grants it.
The two elevated tools that would use it (`app_control`, `set_location_mode`) have no executor yet
(issue #240). Reviewers who see an exported provider guarded by `INTERACT_ACROSS_USERS_FULL` may ask.
Describe it as an optional power-user bridge that is off by default. If the question comes back, drop
the dependency from the Play build until the tools exist.

## Component by component

| Entry | Why Sotto uses it | Policy and URL | Allowed? | Console form |
|---|---|---|---|---|
| `RECORD_AUDIO` | Push to talk, wake word, assistant gesture. Audio is transcribed on the phone and discarded. | [Sensitive information](https://support.google.com/googleplay/android-developer/answer/9888170): dangerous permission, runtime request with a clear explanation, honor a refusal. | Yes | Data safety. The runtime prompt is the disclosure. |
| `CAMERA` (and `camera.any` not required) | Scan the pairing QR code. Frames are decoded on the phone. | Same. | Yes | Data safety. |
| `INTERNET`, `ACCESS_NETWORK_STATE` | The link to the user's Mac and the relay. | Normal permissions. | Yes | Data safety and the privacy policy network list. |
| `FOREGROUND_SERVICE`, `FOREGROUND_SERVICE_SPECIAL_USE` | The standing Mac link. | [Foreground services](https://support.google.com/googleplay/android-developer/answer/13392821). | Yes, reviewed. | App content > Foreground services. |
| `FOREGROUND_SERVICE_MICROPHONE` | Wake-word listening. | Same; voice assistant commands are a listed use. | Yes | App content > Foreground services. |
| `POST_NOTIFICATIONS` | Link notification and alerts. | Runtime request on Android 13+. | Yes | None. |
| `RECEIVE_BOOT_COMPLETED` | Prompt to re-arm the wake word after reboot or update. | Normal permission; the microphone service is not started from it on Android 14+. | Yes | None. |
| `SEND_SMS` | `send_sms` tool, after per-use confirmation. | [SMS and Call Log](https://support.google.com/googleplay/android-developer/answer/10208820). | Only as default Assistant. See risk 2. | App content > Sensitive app permissions > SMS and Call Log. |
| `CALL_PHONE` | `place_call` tool through `ACTION_CALL`, after confirmation. | The SMS and Call Log page does not list `CALL_PHONE`, and says the dial intent needs no permission. Runtime request rules apply. | Yes, low risk. Using `ACTION_DIAL` would drop the permission. | Data safety only. |
| `READ_CALENDAR`, `WRITE_CALENDAR` | Calendar tools, off by default. | [Sensitive information](https://support.google.com/googleplay/android-developer/answer/9888170): runtime request (the page uses `READ_CALENDAR` as its example). | Yes | Data safety. |
| `READ_CONTACTS` | Resolve a spoken name to a number on the phone. | Same page, contacts section. See risk 3. | Yes, with a justification. | Data safety; a permissions declaration may appear in the Console. |
| `com.android.alarm.permission.SET_ALARM` | Timer and alarm tools, handed to the clock app. | Normal permission. | Yes | None. |
| `moe.shizuku.manager.permission.API_V23` | Optional Shizuku bridge. | None names it. See risk 8. | Probably | None. |
| `DYNAMIC_RECEIVER_NOT_EXPORTED_PERMISSION` | Added by AndroidX, signature level, own package. | n/a | Yes | None. |
| `MainActivity` (launcher, `ASSIST`, `VOICE_COMMAND`, `VOICE_ASSIST`) | App entry and assist gesture. | n/a | Yes | None. |
| `ToolLoopService` (`specialUse`) | See risk 5. | Foreground services. | Yes, reviewed. | Foreground services. |
| `WakeWordService` (`microphone`) | See risk 5. | Foreground services. | Yes | Foreground services. |
| `WakeWordReArmReceiver` (`BOOT_COMPLETED`, `MY_PACKAGE_REPLACED`) | Re-arm prompt. | n/a | Yes | None. |
| `SottoVoiceInteractionService`, `SottoVoiceInteractionSessionService` (`BIND_VOICE_INTERACTION`) | The assistant role. The system binds them. | No Play declaration. The SMS policy ties SMS use to this role. | Yes | None. |
| `SottoRecognitionService` (`RECORD_AUDIO` guarded) | Required by Android for an assistant to publish a recognizer. It declines system requests. | n/a | Yes | None. |
| `SottoNotificationListenerService` (`BIND_NOTIFICATION_LISTENER_SERVICE`) | `read_notifications` tool. User enables it in system settings. | No dedicated Play form. Notification text is personal data under [User Data](https://support.google.com/googleplay/android-developer/answer/10144311): disclose it in the privacy policy and Data safety. | Yes | Data safety. |
| `ShizukuProvider` (exported, `INTERACT_ACROSS_USERS_FULL`) | Shizuku binder delivery. | See risk 8. | Probably | None. |
| AndroidX `InitializationProvider`, `ProfileInstallReceiver`, CameraX `MetadataHolderService` | Library plumbing. | n/a | Yes | None. |
| `<queries>` | None declared. | [QUERY_ALL_PACKAGES](https://support.google.com/googleplay/android-developer/answer/10158779) not declared. | n/a | None. |
| Accessibility service | None declared. | [AccessibilityService API](https://support.google.com/googleplay/android-developer/answer/10964491) does not apply. | n/a | None. |

## Draft answers for the Console forms

### SMS and Call Log declaration (`SEND_SMS`)

Use case: Default Assistant handler.

> Sotto is a voice assistant that the user selects as their default digital assistant in Android settings.
> One assistant feature is hands-free texting: the user says "text Mom I'm running late", Sotto shows the
> recipient and the message, and sends it only after the user confirms by voice or on screen. The feature
> is off until the user turns on the Send text tool, and Sotto asks for the permission only then. Sotto
> does not read, receive or store the user's messages and does not request any Call Log permission. No
> message content is sent to the developer.

### Foreground service: `specialUse` (`ToolLoopService`)

> Feature: a standing, end-to-end-encrypted connection between the user's phone and the user's own
> computer. While it is up, the assistant on the computer can run phone actions the user has enabled
> (set a timer, send a confirmed text) and the phone's chat history stays in sync.
> Impact if interrupted: phone actions requested from the computer fail until the app is reopened, and the
> user sees a persistent notification saying the link paused.
> Video: open the app, pair with the computer, show the persistent notification, ask the assistant to set a
> timer while the app is in the background, and show the timer start.

### Foreground service: `microphone` (`WakeWordService`)

> Feature: the user turns on "Hey Sotto" in Settings. The service listens on the phone for the wake
> phrase so the user can start a voice command hands-free. Audio is processed on the phone and discarded.
> Impact if interrupted: hands-free start stops; push to talk still works. The system microphone
> indicator is shown the whole time.
> Video: turn on the wake word, lock the screen, say the phrase, and show the assistant open.

### `READ_CONTACTS` justification

> Sotto resolves a spoken contact name ("call Dan") to a number on the phone so a voice command can reach
> the right person. The contact book is read only after the user enables the text or call tool and only
> to match the name the user spoke. Phone numbers stay on the phone and are never sent to the developer or
> to the user's computer. A picker cannot serve a hands-free voice command.

### App access

> The app is a client for the user's own computer. Full function needs a Mac with Apple silicon running the
> free Sotto app. Instructions and a video of a full voice turn are at `<REVIEW_VIDEO_URL>`. Without a
> paired computer, the app still opens, shows onboarding, and explains pairing.

### Ads

No ads.

### Target audience

18 and over. Not designed for children.

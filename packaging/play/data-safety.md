# Data safety form

Answers for Play Console > App content > Data safety. They match `docs/privacy.html`. If one changes,
change the other in the same PR. Definitions come from the
[Data safety help page](https://support.google.com/googleplay/android-developer/answer/10787469):
"collect" means data leaves the device, and the page exempts data processed only on the device and data
that is end-to-end encrypted so that nobody but sender and recipient can read it, the developer included.

## The position, and why

Sotto's authors operate no server. Everything the phone sends goes to the user's own Mac over an
end-to-end-encrypted QUIC connection, directly or through a relay that only sees ciphertext. Audio and
contacts are processed on the phone. Chat text and tool results go only to the user's own Mac, which the
on-device and end-to-end-encrypted exemptions can cover. The one exception is Device or other IDs: the
default relay (number0) sees the phone's stable public key and IP address, so declare that one type as
collected, processed ephemerally, for app functionality. That makes the first answer below Yes.

Whether to also declare the phone-to-Mac transfer is a judgment call, because the Mac is the user's own
machine and the page does not mention that case by name. If you prefer the conservative route, or Play
pushes back, use the fallback table at the end. Over-disclosing is safe. Under-disclosing is what gets an
app removed.

## Questions and answers

| Question | Answer |
|---|---|
| Does your app collect or share any of the required user data types? | Yes, only Device or other IDs (see its row), unless you take the fallback route |
| Is all of the user data collected by your app encrypted in transit? | Yes (all data that leaves the phone goes over QUIC with TLS 1.3). Answer shown only if you take the fallback route. |
| Do you provide a way for users to request that their data is deleted? | Yes. Settings > Erase removes local data and unpairs. The authors hold no copy. |
| Data types: Location | None. The app declares no location permission. |
| Data types: Personal info (name, email, user IDs, address, phone number, other) | Not collected. Contact names and numbers are matched on the phone and not sent to the developer. |
| Data types: Financial info | None |
| Data types: Health and fitness | None |
| Data types: Messages (emails, SMS or MMS, other in-app messages) | Not collected. The app can send a text on request. It does not read messages. Chat text goes only to the user's own Mac. |
| Data types: Photos and videos | None. Camera frames are decoded for the pairing QR code and dropped. |
| Data types: Audio (voice or sound recordings, music, other audio) | Not collected. Speech is transcribed on the phone and discarded. |
| Data types: Files and docs | None |
| Data types: Calendar | Not collected by the developer. Event results go to the user's own Mac when the user enables the calendar tools. |
| Data types: Contacts | Not collected. Matched on the phone only. |
| Data types: App activity | None |
| Data types: Web browsing | None |
| Data types: App info and performance (crash logs, diagnostics, other) | None sent. A local diagnostics log stays on the phone and is exported only by the user. |
| Data types: Device or other IDs | Collected, processed ephemerally, for app functionality. The default relay (number0, `*.relay.n0.iroh.link`) sees the phone's stable iroh public key and its IP address while it forwards ciphertext. The authors never receive either, but the relay is a third party, so declare it. A self-hosted relay avoids number0. |
| Is any of the data collected optional or required, and for which purpose? | Device or other IDs: required, app functionality. Under the fallback, the rows below are optional (each tool is off until enabled). |
| Independent security review (optional badge) | No |
| Committed to follow the Families Policy | No. The app is not designed for children. |

## Fallback: declare what flows to the user's own Mac

Use this if you decide to disclose the phone-to-Mac transfer. Mark every row "Collected", "Not shared",
"Optional", "Processed ephemerally: no" (except Device or other IDs, below), purpose "App functionality". Add "Data is encrypted in transit: yes"
and "Users can request deletion: yes".

| Data type | Why it is listed |
|---|---|
| Messages > Other in-app messages | Chat text sent to the Mac. |
| Audio > Voice or sound recordings | Listed only to be safe. The phone does not send audio to the Mac in normal use. Leave it out unless the app starts sending audio. |
| Calendar | Event titles and times, when the calendar tools run. |
| Contacts | Contact names the user speaks, passed to the Mac as part of the chat text. Numbers stay on the phone. |
| App activity > Other actions | Tool calls and results, such as notification text returned by the notifications tool and the full clipboard text returned by the clipboard read tool (stored in chat history on the Mac). |
| Device or other IDs | The phone's iroh public key and IP address, seen by the default relay. Mark "Processed ephemerally: yes" for this row only. |

Nothing is "shared" in any case: the Mac is operated by the user, not by a third party.

## Security practices section

- Data is encrypted in transit: yes.
- You can request that data be deleted: yes, in the app (Erase) and by deleting the Mac's database.
- Follows Play Families policy: no.
- Independent security review: no.

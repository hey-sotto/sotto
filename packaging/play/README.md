# Google Play closed test

Everything needed to put sotto in front of Play's closed testers. The application id is
`com.doyledit.sotto` and becomes permanent on the first upload.

| File | What it is |
|---|---|
| `policy-audit.md` | Every permission and component against Play policy, the risks, and draft form answers. Read it first. |
| `listing.md` | Store listing text, category, contact details, graphics list. |
| `data-safety.md` | Answers to the Data safety form. |
| `content-rating.md` | Answers to the IARC questionnaire. |
| `tester-call.md` | A public post asking for 12 testers. |
| `../../docs/privacy.html` | The privacy policy, published at `https://sotto.doyled-it.com/privacy.html`. |

Contact addresses are set: `support@sotto.doyled-it.com` on the listing and `privacy@sotto.doyled-it.com` in
`docs/privacy.html`. Placeholders to fill before use: `<OPT_IN_LINK>`, `<REVIEW_VIDEO_URL>`. Keep personal details out of the repository: it is public.

## Build the bundle

The release key stays outside the repository and Gradle never signs. Build, then sign the bundle with
`jarsigner`.

```bash
scripts/build-android-sidecar.sh          # needs ANDROID_NDK_HOME, cargo-ndk, the aarch64-linux-android target
app/scripts/fetch-wake-models.sh          # gitignored wake-word models
scripts/fetch-sherpa-models.sh            # sherpa AAR and the speech models
cd app && ./gradlew :app:bundleRelease
```

Output: `app/app/build/outputs/bundle/release/app-release.aab`. A bundle task turns on the install-time
asset pack `sotto_models` (the speech models, about 620 MB), because Play caps the base module at 500 MB.
`-Psotto.modelAssetPack=false` turns it off. Details are in `app/CLAUDE.md`, "Play bundle". The version
comes from `VERSION` (versionName `0.41.1`, versionCode `4101` at the time of writing). A new upload needs
a higher versionCode than any earlier upload, so the version bump on `main` has to land first.

Sign with your upload key:

```bash
jarsigner -keystore <KEYSTORE> -sigalg SHA256withRSA -digestalg SHA-256 \
  app-release.aab <KEY_ALIAS>
```

## Console steps, in order

1. Create the app: name `sotto`, default language English, App, Free. Accept the declarations.
2. Set up your app > App access: choose "All or some functionality is restricted" and paste the App access
   text from `policy-audit.md`. Record the review video first.
3. Ads: No ads.
4. Content rating: fill the questionnaire from `content-rating.md`.
5. Target audience: 18 and over.
6. Data safety: answers from `data-safety.md`. Privacy policy URL: `https://sotto.doyled-it.com/privacy.html`.
   Publish the docs first, so the URL resolves.
7. Foreground services: declare `specialUse` and `microphone` with the text and videos from `policy-audit.md`.
8. Sensitive app permissions: SMS and Call Log declaration for `SEND_SMS`. Choose "Default Assistant handler".
   The app offers and sends texts only while sotto holds the Assistant role (audit risk 2).
9. Other declarations the Console lists (government app, financial features, health): No.
10. Store listing: text from `listing.md`, icon, feature graphic, screenshots.
11. Testing > Closed testing > Create track. Add testers (email list or Google Group). Create release,
    upload the signed `.aab`, accept Play App Signing (the first upload registers your upload key), write
    release notes, send for review. Copy the opt-in link into `tester-call.md` and post it.
12. Keep 12 or more testers opted in for 14 consecutive days. Then Dashboard > Apply for production, and
    summarize tester feedback. Review usually takes 7 days or fewer
    ([requirements](https://support.google.com/googleplay/android-developer/answer/14151465)).
13. After approval, flip `PLAY_STORE_LIVE` in `docs/download.html` (once that page is on `main`).

## Things that need a human

- A device check of the bundle install: speech models load from the asset pack, wake word works, pairing works.
- The review video and the foreground service videos.
- The decision on `SEND_SMS` (audit risk 2) and the in-app privacy policy link (audit risk 4).
- `docs/download.html` is on the open download-page PR and not on `main`. When it lands, add the
  `privacy.html` link to its footer. `test_privacy_page.py` checks it as soon as the file exists.

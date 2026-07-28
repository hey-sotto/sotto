# Sotto brand assets

The canonical logo, delivered by the designer and cleaned for the repo. The mark is a
"shush in a speech bubble": a finger-to-lips profile read as negative space inside a
chat bubble whose three dots are amber. It fuses the two things that define Sotto, a
voice product (bubble, dots) that keeps what you say private (the shush).

## Vector sources (the source of truth)

| File | What it is |
|------|------------|
| `sotto-lockup.svg` | Full horizontal lockup: mark + "Sotto" wordmark + "Private. Self-hosted." Near-black background baked in. |
| `sotto-mark.svg` | The mark alone, transparent, tight viewBox. Full colour (cream silhouette + amber dots). |
| `sotto-mark-mono.svg` | The mark as a single colour via `currentColor`, for template / tinted contexts. |
| `sotto-icon.svg` | App-icon tile: the mark centred on a near-black rounded square (macOS squircle radius). |

Palette (matches the design site and `SottoTheme`): near-black `#0B0D10`, amber
`#FFB454`, and two creams the designer uses deliberately, `#E9E5D9` for the wordmark and
the slightly warmer `#E8DDCA` for the mark silhouette.

## Where each asset is wired in

- **macOS app icon** (Dock + Finder): `mac-app/Resources/AppIcon.icns`, copied into the
  bundle by `mac-app/scripts/package.sh` and named by `CFBundleIconFile` in the rendered
  `Info.plist` (`BundleManifest`).
- **Android launcher**: `app/app/src/main/res/drawable/ic_launcher_foreground.xml` (full
  colour) and `ic_launcher_monochrome.xml` (themed icons, Android 13+), on the
  `#0B0D10` `ic_launcher_background`. These are VectorDrawable translations of
  `sotto-mark.svg` (Android cannot use SVG directly).
- **Docs site** (`docs/index.html`): `favicon.svg` / `favicon-16.png` / `favicon-32.png`
  / `apple-touch-icon.png`, plus an inline `<symbol id="sotto-mark">` used in the nav and
  hero.
- The macOS **menu-bar** item deliberately stays the live `WaveformGlyph` (it signals
  service health), so it is not the static mark.

## Regenerating the raster outputs

`brand/build-icons.sh` derives the `.icns` and the docs favicons from the vector sources
(needs `rsvg-convert` and macOS `iconutil`). The Android VectorDrawables and the inline
HTML `<symbol>` are hand-maintained vector translations of `sotto-mark.svg`; if the mark
geometry ever changes, update those by hand too.

# Homebrew cask kit

Not published yet. This folder holds what is needed to publish the Sotto cask in a
`hey-sotto/tap` repository once the first notarized release exists.

- `sotto.rb.template`: the cask, with `@VERSION@` and `@SHA256@` placeholders. It
  requires Apple Silicon and macOS 14 (Sonoma), matching `mac-app/Package.swift`.
- `update-cask.sh TAG`: downloads `Sotto-X.Y.Z.dmg` from the release with `gh`,
  computes its sha256, and prints the rendered cask to stdout.

To publish a release to the tap:

```bash
packaging/homebrew/update-cask.sh v1.2.3 > ../homebrew-tap/Casks/sotto.rb
```

Commit and push in the tap repository. People then run
`brew install --cask hey-sotto/tap/sotto`, the command shown on the download page.

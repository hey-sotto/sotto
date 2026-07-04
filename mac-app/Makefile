# Convenience targets for the SOTTO macOS supervisor.
# The component gate (see ../CLAUDE.md) is `make lint test`.
.PHONY: build test lint package clean

build:
	swift build

test:
	swift test

lint:
	swiftformat --lint . && swiftlint

# Assemble dist/Sotto.app and dist/Sotto-<version>.dmg. Set SOTTO_CODESIGN_IDENTITY
# to sign for distribution; see README.md for notarization.
package:
	./scripts/package.sh

clean:
	rm -rf .build dist

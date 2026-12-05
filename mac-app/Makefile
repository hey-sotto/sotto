# Convenience targets for the sotto macOS supervisor.
# The component gate (see ../CLAUDE.md) is `make lint test`.
.PHONY: build test lint package clean

build:
	swift build

test:
	swift test

lint:
	swiftformat --lint . && swiftlint

# Assemble dist/sotto.app and dist/sotto-<version>.dmg. Set SOTTO_CODESIGN_IDENTITY
# to sign for distribution; see README.md for notarization.
package:
	./scripts/package.sh

clean:
	rm -rf .build dist

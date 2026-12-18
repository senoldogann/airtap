.PHONY: native hud ios ui test check ci hooks demo doctor

native:
	mkdir -p airtap/bin
	swiftc -O native/airtap-mac.swift -o airtap/bin/airtap-mac \
		-framework ScreenCaptureKit -framework Vision -framework CoreImage \
		-framework AppKit -framework ApplicationServices -framework CoreMedia -framework Carbon -framework VideoToolbox

hud:
	mkdir -p airtap/bin
	swiftc -O macos/AirtapHUD.swift -o airtap/bin/airtap-hud \
		-framework SwiftUI -framework AppKit -framework CoreImage -framework Foundation

ios:
	cd ios/Airtap && xcodegen generate
	xcodebuild -project ios/Airtap/Airtap.xcodeproj -scheme Airtap \
		-destination 'generic/platform=iOS Simulator' -configuration Debug build CODE_SIGNING_ALLOWED=NO

ui:
	cd frontend && pnpm build

test:
	.venv/bin/pytest -v

check:
	scripts/check.sh

ci:
	scripts/ci-local.sh

hooks:
	git config core.hooksPath .githooks

demo:
	.venv/bin/airtap demo

doctor:
	.venv/bin/airtap doctor

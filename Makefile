ID := tapcards
PYTHON ?= python3
.PHONY: check build package test-integration
check:
	cargo fmt --check
	cargo clippy --locked --all-targets -- -D warnings
	cargo clippy --locked --target wasm32-wasip2 --lib -- -D warnings
	cargo test --locked
	node --check static/app.js
build:
	RUSTFLAGS="$(RUSTFLAGS) --remap-path-prefix=$(or $(CARGO_HOME),$(HOME)/.cargo)=/cargo" cargo build --locked --release --target wasm32-wasip2
	cp $(or $(CARGO_TARGET_DIR),target)/wasm32-wasip2/release/$(ID).wasm wasm/$(ID).wasm
package: build
	$(PYTHON) dev/package.py
test-integration: package
	node dev/ui-test.cjs
	$(PYTHON) dev/host.py

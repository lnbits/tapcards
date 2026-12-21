# Tap Cards

Rust WASM migration of [lnbits/boltcards](https://github.com/lnbits/boltcards/tree/49b5bab642f357ba534778526ba710ac89130c8d) for LNbits [dev 65ac92cb](https://github.com/lnbits/lnbits/commit/65ac92cb83845e841560c122f2f4f53720c8f9ae). Use an isolated FakeWallet instance and disposable test data. No Python database import, registry change or release is included.

## Test card lifecycle

Use synthetic UIDs and disposable test keys only. Create a card for an owned Lightning wallet. Import personalized K1 and K2, or leave every key blank to generate a paused test card. An optional management key K0 is required for programmer output. Paused cards can issue a UID-bound authorization that expires after two minutes. Both issuing and consuming it require the owner. The management screen hides the resulting private programmer data after one minute. Resume after the simulated writer confirms programming. The wipe action returns the last programmer payload, erases the stored keys and retires the card. Do not lose that payload. Retired UIDs stay reserved to prevent reuse.

Review the wallet spending cap and destination policy before approving the separate background grant. An authenticated SUN scan verifies the UID, MAC and strictly increasing counter. A challenge expires in two minutes and is invalidated by a later scan, pause or limit change. Per-tap and UTC daily limits are enforced again before submitting a payment. Each invoice hash can be attempted once. Only a confirmed failure restores the reserved allowance. Reconcile checks unresolved payments on the owning wallet. If the result cannot be established, leave the transfer reserved and inspect wallet history.

The public top-up page and the withdrawal response's LNURL-pay refund link create invoices to the linked Lightning wallet. Incoming payments are recorded separately from spending allowance. Transaction history tracks taps, reservations, failed and successful payouts, refunds and top-ups.

## Test coverage and limits

Synthetic cards, independent AES fixtures and FakeWallet exercise provisioning, tampering, replay, disablement, definite failure, pending and recovered payouts, single-use withdrawals, incoming settlement and refunds. Chromium verifies owner controls and public top-up checkout on desktop and mobile.

No real NFC card, external wallet or third-party programmer was used. Provisioning is an authenticated owner workflow. Existing writers expecting public key delivery need an adapter. Test keys reside in private extension storage without an additional hardware-backed vault. No per-client IP or user-agent logging. A missing payment record or interrupted invoice creation requires manual investigation.

## Build and verification

Use Rust 1.96.1, Node.js 24 and Python 3.12. Set `LNBITS_CORE_PATH` to an absolute path to the clean LNbits checkout linked above. In that checkout, run `uv sync --locked`, `npm ci --ignore-scripts` and `npx playwright install chromium`. From this repository run

    rustup target add wasm32-wasip2
    make check
    make test-integration PYTHON="$LNBITS_CORE_PATH/.venv/bin/python"
    (cd dist && shasum -a 256 -c SHA256SUMS)

The CI verify job checks formatting, Clippy on native and WASI targets, Rust tests, the release component, ZIP integrity, Wasmtime exports, manifest permissions and activation on a disposable LNbits host. Chromium exercises the LNbits wrapper at 1440 and 390 pixels. The harness adapts code from LNbits OfflinePOS and Twenty One. See the included licenses. The original tile image is from the linked Python extension.

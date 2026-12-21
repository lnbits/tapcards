# Tap Cards

Rust WASM migration of [lnbits/boltcards](https://github.com/lnbits/boltcards/tree/49b5bab642f357ba534778526ba710ac89130c8d) for LNbits [dev 19b80723](https://github.com/lnbits/lnbits/commit/19b80723d1bc3a4207b03efc76819c7825fedb83). Use an isolated FakeWallet instance and disposable test data. No Python database import, registry change or release is included.

## Test card lifecycle

Use synthetic UIDs and disposable test keys only. Disable request-body logging for the management endpoint before submitting any private data. Create a card for an owned Lightning wallet. Import personalized K1 and K2, or leave every key blank to generate a paused test card. An optional management key K0 is required for programmer output. Paused cards can issue a UID-bound authorization that expires after two minutes. Both issuing and consuming it require the owner. The management screen hides the resulting private programmer data after one minute. Resume after the simulated writer confirms programming. Requesting a wipe locks the card. If the response is lost, request wipe data again with a fresh authorization. Only confirm after a successful simulated wipe. Choose retirement to erase keys or rotate to prepare fresh keys for the same UID. Rotation resets the counter and preserves spending history. Retired UIDs stay reserved to prevent reuse.

Review the wallet spending cap and destination policy before approving the separate background grant. An authenticated SUN scan verifies the UID, MAC and strictly increasing counter. A challenge expires in two minutes and is invalidated by a later scan, pause or limit change. Per-tap and UTC daily limits are enforced in millisatoshis before submitting a payment. Invalid and expired invoices are rejected before reserving allowance. Each invoice hash can be attempted once. Only a confirmed failure restores the reserved allowance. Reconcile checks unresolved payments on the owning wallet. After a lost response, it requires a tagged outgoing payment with a matching hash, amount and time. If the result cannot be established, leave the transfer reserved and inspect wallet history.

The public top-up page and the withdrawal response's LNURL-pay refund link create invoices to the linked Lightning wallet. Incoming payments are recorded separately from spending allowance. Transaction history tracks taps, reservations, failed and successful payouts, refunds and top-ups. Export the current page as CSV. Reloading a checkout in the same tab recovers the original invoice. For interrupted issuance, enter the original incoming payment hash in the dashboard. The host verifies the source binding before recovery. A recovered hash alone cannot reproduce a lost BOLT11 invoice.

## Test coverage and limits

Synthetic cards, independent AES fixtures and FakeWallet exercise provisioning, wipe recovery, key rotation, tampering, replay, disablement, definite failure, pending and recovered payouts, single-use withdrawals, incoming settlement and refunds. A lost response, an incoming-only payment and interrupted invoice creation cover recovery. Chromium verifies owner controls, CSV confirmation, public top-up checkout and reload on desktop and mobile.

No real NFC card, external wallet or third-party programmer was used. Provisioning is an authenticated owner workflow. Existing writers expecting public key delivery need an adapter. Test keys reside in private extension storage without an additional hardware-backed vault. No per-client IP or user-agent logging. Missing payment evidence requires manual investigation. Fractional-sat allowance arithmetic is unit-tested. External fractional payouts are unverified.

## Build and verification

Use Rust 1.96.1, Node.js 24 and Python 3.12. Set `LNBITS_CORE_PATH` to an absolute path to the clean LNbits checkout linked above. In that checkout, run `uv sync --locked`, `npm ci --ignore-scripts` and `npx playwright install chromium`. From this repository run

    rustup target add wasm32-wasip2
    make check
    make test-integration PYTHON="$LNBITS_CORE_PATH/.venv/bin/python"
    (cd dist && shasum -a 256 -c SHA256SUMS)

The CI verify job checks formatting, Clippy on native and WASI targets, Rust tests, the release component, ZIP integrity, Wasmtime exports, manifest permissions and activation on a disposable LNbits host. Chromium exercises the LNbits wrapper at 1440 and 390 pixels. The harness adapts code from LNbits OfflinePOS and Twenty One. See the included licenses. The original tile image is from the linked Python extension.

# Tap Cards

Rust WASM migration of [lnbits/boltcards](https://github.com/lnbits/boltcards/tree/49b5bab642f357ba534778526ba710ac89130c8d) for LNbits [dev 4b32abc8](https://github.com/lnbits/lnbits/commit/4b32abc8d08782eddfd8f204afac73784259c6c6). Version 0.2.0 is a development prerelease. Use an isolated FakeWallet instance, synthetic UIDs and disposable test keys only. The manifest minimum is 1.8.0-rc1 with the APIs in the linked dev revision.

## Provision a test card

Choose an owned Lightning wallet. Leave the key fields blank to generate a paused test card. Alternatively, import distinct personalized metadata and MAC keys with the last known counter. An independent management key is required for programmer output. The browser encrypts key imports using the LNbits checkout's locked nostr-tools NIP-44 implementation. The authenticated management API issues an owner-scoped, one-use challenge valid for 60 seconds. Core decrypts the envelope locally. This workflow needs no relay or Nostr identity. Direct plaintext key imports are rejected.

Pause the card and choose **Provision test card**. The two simulated writer adapters use authenticated POSTs to `/api/v1/ext/tapcards/manage`. First send `action=authorize` with the card ID, format and wipe flag. Then send `action=provision` with the same arguments, the corresponding UID field and the returned token. Both calls require the same authenticated owner. The token can be used once within two minutes.

- The default `standard` format takes `uid` and returns lowercase fields including `protocol_name` and `lnurlw_base`.
- The `uid-post` format takes `UID` and returns the uppercase Bolt Card response including `PROTOCOL_NAME`, `LNURLW` and `LNURLW_BASE`.

Programmer responses contain private test keys. Keep the screen private and never record the output. The UI clears the data after one minute or when hidden. Resume only after the simulated writer confirms programming. Requesting a wipe locks the card. A lost wipe response requires fresh authorization. After a successful simulated wipe, retire the card to erase stored keys or rotate them for the same UID. Rotation resets the counter and preserves spending history. Retired UIDs stay reserved.

## Spending and recovery

Review the wallet spending cap and destination policy before approving the separate background grant. An authenticated SUN scan verifies the UID, MAC and strictly increasing counter. A challenge expires in two minutes and is invalidated by a later scan, pause or limit change. Invalid or expired invoices are rejected before reserving allowance. Each invoice hash can be attempted once.

Per-tap and UTC daily limits accept whole sats or decimal strings with up to three fractional digits. Limits and the fixed invoice amount are checked in integer millisatoshis before payment. The minimum payout is one sat. A smaller remainder cannot be spent. The whole-sat wallet grant is independent and must cover the invoice. The suggested grant rounds down visibly and users must explicitly authorize any higher cap. The host call's whole-sat ceiling accommodates the original signed invoice without changing the amount.

Use **View transactions** to inspect a card across history pages. The wallet filter applies across pages. Each page contains up to 100 records in stable ID order, displayed newest first within that page. Type and review filters and CSV exports apply to the current page. History includes counters, timestamps, payments, reservations, refunds and top-ups.

- For an uncertain withdrawal, select **Reconcile**. After a lost response, recovery requires a tagged outgoing payment from the same wallet matching the hash, amount and time. A pending match is refreshed and checked against outgoing history again. Only a confirmed failure restores reserved allowance. If evidence is missing, keep the transfer reserved and inspect the wallet and funding source. Never retry an uncertain payment.
- The public top-up page and the withdrawal's LNURL-pay refund link create invoices to the linked Lightning wallet. Core's invoice creator uses whole sats, so fractional incoming amounts are rejected. Incoming payments do not increase spending limits. Reloading a checkout in the same tab recovers the original invoice.
- After interrupted invoice creation, use **Find original invoice** to search the wallet for the unique memo reference, or enter the original incoming payment hash from the wallet. The host must verify the source binding before recovery. If issuance predates this release, use the hash. **Check receipt** refreshes a pending or failed payment for late settlement. A hash cannot reproduce a lost BOLT11 invoice.

## Upgrade and limitations

Migration 2 adds an owner-scoped import challenge table. Existing cards, integer limits, counters, reservations and history remain in place. No new permissions. Legacy records containing a plus sign in place of a leading hexadecimal zero now fail validation and the corresponding UID remains reserved. Review malformed records before further use. No Python database import is provided.

On [the tested core revision](https://github.com/lnbits/lnbits/tree/4b32abc8d08782eddfd8f204afac73784259c6c6/lnbits/core/wasm_ext), `routes/api.py` passes path, query and body values to the guest. The WIT and `api/host.py` provide no trusted privacy-preserving client metadata or isolated card-key vault. Events, schedules and WebSockets cannot supply the original HTTP peer. Tap Cards records counters and timestamps and does not infer a client IP or user agent from caller-supplied fields. Key material remains server-readable in private extension storage. Core's `lnbits/middleware.py` can audit request bodies before guest validation. Disable request, query and response logging for these routes. Use HTTPS beyond a local test fixture.

Synthetic cards, independent AES fixtures and FakeWallet exercise authenticated provisioning, writer formats, owner isolation, tampering, replay, wipe, rotation, concurrent claims, definite failure, pending and recovered payouts, incoming settlement and refunds. The fractional test checks an exact 2,001 msat wallet debit and rejects 2,002 msat against the remaining allowance. No real NFC hardware, external payment backend or third-party programmer was used. Writers requiring public key delivery need an authenticated adapter.

## Build and verification

Use Rust 1.96.1, Node.js 24 and Python 3.12. Set `LNBITS_CORE_PATH` to an absolute path to the clean LNbits checkout linked above. In that checkout, run `uv sync --locked`, `npm ci --ignore-scripts` and `npx playwright install chromium`. From this repository run

    rustup target add wasm32-wasip2
    make check
    make test-integration PYTHON="$LNBITS_CORE_PATH/.venv/bin/python"
    (cd dist && shasum -a 256 -c SHA256SUMS)

The CI verify job checks formatting, Clippy on native and WASI targets, Rust tests, the release component, ZIP integrity, Wasmtime exports, manifest permissions, activation and a populated upgrade from the published v0.1.0 ZIP on a disposable LNbits host. Chromium exercises the LNbits wrapper at 1440 and 390 pixels. Packaging copies the core checkout’s locked nostr-tools browser bundle and licenses into the ZIP. The harness adapts code from LNbits OfflinePOS and Twenty One. See the included licenses. The original tile image is from the linked Python extension.

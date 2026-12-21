# Tap Cards 0.2.0 development prerelease

For isolated FakeWallet testing with synthetic cards and disposable keys. Requires LNbits 1.8.0-rc1 with the APIs in [tested dev commit 4b32abc8](https://github.com/lnbits/lnbits/commit/4b32abc8d08782eddfd8f204afac73784259c6c6).

- Added encrypted owner-only imports and two authenticated writer response formats. Plaintext key imports are rejected.
- Added exact millisatoshi spending limits, daily balances, card history filters and payment references in CSV exports.
- Improved reconciliation for missing payment references, interrupted invoice creation and late settlement. Uncertain withdrawals stay reserved.

No new permissions. Migration 2 adds import challenges and retains existing cards, counters, limits and history. Malformed legacy hexadecimal identifiers fail closed and remain reserved.

One sat is the minimum withdrawal. Grants and incoming invoices use whole sats. Core lacks an isolated card-key vault and trusted anonymized client metadata. Keep request and response logging disabled. Hardware, external wallet providers and third-party writers remain unverified. Writers requiring unauthenticated key delivery are unsupported.

Install the ZIP after verifying it against SHA256SUMS. See the [original Bolt Cards extension](https://github.com/lnbits/boltcards).

# Wallet Server V1 Build 40 Development

Tests exercise same-template reprepare after an unsigned preview closes,
confirmed cancellation and lost replies, a late Prepare committing after
cancellation, delivered approvals and broadcast holds, and handoff evidence
when an Agent response is full or concurrently cancelled. The workflow uses
the existing current funding checks. The Desktop preview snapshot is tested
for session scope, absent or stale funding, duplicate inputs and fee
metadata without writes to a template, draft or transaction ledger. No live
wallets or nodes were used.

## Build 39 baseline

Isolated workflow tests cover expired unused and undispatched approvals,
continuation of the original pinned review, durable replay tombstones,
preserved input reservations for delivered approvals, stale signer checks,
and reason-only diagnostics. Build 38 handling of interrupted replies is
covered by the regression suite. No production accounts or wallets were used.

## Build 38 baseline

Build 38 adds bounded HTTP timing diagnostics and stops a second reply after
an interrupted Agent or Desktop v2 workflow response. Packaged loopback tests
cover interrupted poll, interrupted Prepare and same-review recovery without
creating a signing request. Desktop Build 21 retains the account and reviewed
workflow through independently simulated node expiry and transport loss.
A signed relay test requires a fresh proof after a node token changes. The
packaged executable passed startup and IPv4/IPv6 health checks. Live SSH
failure attribution and real Bitcoin operations were outside these fixtures.

## Build 37 baseline

The paired fixture uses the extracted Desktop Build 20 and Server Build 37
packages, a real OPAQUE login, the protected Desktop HTTP adapter, the legacy
coin-selection and PSBT constructor with invented spendable inputs, and an
isolated approval transport. A no-Core originating Desktop reviews and prepares
a two-owner payday, routes two different signer approvals, verifies progress
after each returned proof, and then separately requests Send. The simulated
broadcast receipt is checked against the final bytes through the existing
selected-node verification function. No node signing or broadcast RPC is
called. Desktop package fixtures check its independent proof and review logic.

Server fixtures reject unsigned Send, incorrect, wrong-wallet, changed-output
and duplicate signing results, funding assignments without approval, an
altered transaction ID or final bytes, request and destination substitution,
and unverified broadcast bytes. Fixtures cover maximum with no source change,
native SegWit CLTV multisig with distinct keys, expiry/cancellation and
durable replay reservations. Legacy browser jobs and drafts use their own
data and paths. The installer is checked against the source, and startup and
basic browser and Agent health are exercised on IPv4 and IPv6.

The v2 workflow uses existing supported descriptor wallets and approved
destination policies. Exchange accounts can receive only. This release
requires standard, nonzero change for fixed spends. Use explicit Maximum when
spending an entire source. Unsupported PSBT or script types, incomplete vault
approval, stale local change policy, missing prior transactions and a
broadcaster unable to verify the contributing wallets are refused. Creation or
refresh of a separate vault policy stays outside this workflow. The Server
preserves workflow state for the exact ID, whereas automatic reopening of an
in-flight review after a Desktop restart was not verified. No live upgrade,
production SSH, real Core or funds are involved.

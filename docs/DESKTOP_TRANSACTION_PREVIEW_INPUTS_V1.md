# Private Desktop Transaction Builder funding snapshot v1

An authenticated Desktop can GET `/api/client/v1/transaction-preview-inputs`
through its protected Wallet Server adapter. There is no query string and no
body. The capability is `transaction_preview_inputs_version: 1`. Both the
request and the response are independent of the diagram and its selection.
Keep using the existing Wallets catalogue for recipient addresses and the
existing fees endpoint for fee-rate guidance. Fee rates entered by the user,
the payment graph, change calculation and Send Maximum stay on the Desktop.

Every response is JSON with this exact shape.

```json
{
  "version": 1,
  "server_id": "<64 lowercase hex>",
  "state": "ready",
  "observed_utc": "2026-12-03T11:30:00Z",
  "age_seconds": 3,
  "max_age_seconds": 60,
  "tip": {"height": 100, "hash": "<64 lowercase hex>"},
  "wallets": [{
    "wallet_id": "[\"descriptor\",\"<64 lowercase hex>\"]",
    "status": "ready",
    "available_sats": 50000,
    "locked_sats": 0,
    "change_script_bytes": 22,
    "change_dust_sats": 294,
    "coins": [{"id": "<32 lowercase hex>", "sats": 50000, "weight": 273, "witness": true}]
  }]
}
```

Top-level states are `checking`, `unavailable`, and `ready`. A checking
or unavailable response has null observed time, age and tip, with an empty
wallet array. Retry checking politely after a few seconds. A ready response
has a node-derived tip for the consistent snapshot and an age below 60
seconds. The Desktop should age it from receipt with its monotonic clock
and stop using it when stale. Validate the Server identity against the
authenticated account. Treat values as provisional, even while fresh.

The wallet array is scoped to the current confirmed, non-external family
descriptor funding wallets permitted by Desktop Prepare. An individual wallet
with missing, unconfirmed, inconsistent or unsupported funding data has
`status:"unavailable"`, all four numeric wallet fields null, and an empty
coin array. A ready wallet may have zero coins. For a ready wallet only the
change fields may both be null if the public change policy could not be
derived. The client may still estimate Maximum in that case. Never interpret
missing evidence as an empty wallet or verified spendability.

Coins are ordered by descending sats and then by the same public outpoint
order used by the existing planner. Preserve supplied ties. Opaque coin IDs
are stable only within the same snapshot, and equal IDs across wallet rows
mean the same input. Reject that overlap if both wallets participate. Use
integer amounts, conservative signed input weight and witness flag with the
existing sizing, fee shares and dust rules. A locked amount is advisory and
excluded from the selectable coins. Maximum uses all eligible coins and no
change. Derive recipient script sizes from locally available catalogue
addresses. The bounded response supports up to 64 wallets, 512 coins per
wallet and 4096 coins in a snapshot. An over-limit wallet or snapshot is
unavailable, with no truncated balance accepted as complete.

This GET can queue bounded background read-only observations on the
already connected Core node. It does not reserve change indexes or inputs,
write transaction state, create a PSBT, send any approval or broadcast.
HTTP 401/403 still indicate an invalid session, with no wallet data.
Desktop Next still explicitly submits reviewed operational fields for
Server preparation. Subsequent local signer checks and authorisation remain
independent of the preview.

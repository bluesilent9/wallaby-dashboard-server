# Desktop Transaction Workflow v2

Base: `/api/client/v2/transaction-workflow`. Existing OPAQUE account session,
Host/Origin and protected transport apply. All responses are JSON and no-store.
A supporting Server adds `transaction_workflow_version: 2` to
`GET /api/client/v1/capabilities`. v1 is unchanged. No fallback to web
workspaces. POST calls require explicit human approval in Desktop. Opening,
editing, autosaving and closing send no readable draft.

## Prepare

POST base with exactly:
```
{
 "request_id": "32 lowercase hex, random per review",
 "network": "main",
 "max_fee_sats": 100000,
 "edges": [
  {"from":"[\"descriptor\",\"<64 hex>\"]","to":"<receiving resource ID>",
   "script":"<reviewed scriptPubKey lowercase hex>","amount_sats":12000,"fee_rate":"0","max":false},
  {"from":"[\"descriptor\",\"<64 hex>\"]","to":"network-fee",
   "script":null,"amount_sats":0,"fee_rate":"2.5","max":false}
 ]
}
```
1–256 edges and at most 16 sources. Amounts, max fee, and booleans have exact
JSON types. Fee rate is a nonnegative decimal string with up to eight decimal
places, without exponent. Both a fee contribution and a payment are required.
A maximum payment uses amount 0, and there may be at most one per source.
No draft ID, layout, templates or names. A fixed-amount source must have nonzero standard change in this release.
A source spending exactly all its funds can use explicit maximum. Payment destination IDs are the
current catalogue IDs (including an existing reserved receive ID). A receiving
exchange is not a funding source. The reviewed script must match the current
receiving destination for that ID. Wallet funding uses legacy eligibility,
confirmed family ownership (including other assigned owners), confirmed live
funds, and existing public policy, fee, maximum, change and locktime checks.
A source owner can approve signatures only on an eligible node that can
independently verify the selected wallet and has the local signer material.
A creator's routing request never constitutes the source owner's approval.
The originating Desktop needs a synchronised Server-connected node but no
local Core. At this stage Server inputs, ownership and change are provisional.

The Server scope is its authenticated identity plus the creator UUID and
request ID. An identical retry returns the same immutable proposal. Reuse of
an ID with a different request returns 409, including after cancellation.
Sign or Send with stale bindings, changed routes, or an incomplete signature
set returns 409.

## Snapshot and actions

GET base/{request_id}, successful POST prepare, and all successful actions
return exactly this top-level object:
```
{
 "version":2,"server_id":"<hex>","request_id":"<hex>",
 "intent_hash":"<SHA256 of canonical request JSON>",
 "transaction_hash":"<SHA256 of unsigned non-witness raw transaction bytes>",
 "state":"prepared",
 "psbt":"<base64 v0 PSBT>",
 "resolved":{
  "edges":[{"from":"<resource>","to":"<resource>","script":null,
             "amount_sats":0,"fee_rate":"2.5","max":false}],
  "input_wallets":["<source resource ID in vin order>"],
  "change":[{"wallet_id":"<source>","address":"<mainnet address>","sats":1000}],
  "fee_sats":500,"wallet_fees_sats":{"<source>":500},"vbytes":200,
  "output_policies":[]
 },
 "requirements":[{"wallet_id":"<source>","owner_id":"<uuid>","complete":false,
                  "received":0,"required":1,
                  "inputs":[{"input":0,"received":0,"required":1,"complete":false}],
                  "signers":[{"node_id":"<node>","signer_id":"<hex>","hostname":"<label>"}],
                  "requests":[{"node_id":"<node>","signer_id":"<hex>","state":"pending"}]}],
 "proofs":{"0":{"<PSBT key hex>":"<PSBT value hex>"}},
 "signed_psbt":null,"signed_transaction":null,
 "broadcast_nodes":[{"node_id":"<node>","hostname":"<label>"}],
 "broadcast":null
}
```
Canonical JSON uses sorted keys, no whitespace, ASCII-escaped UTF-8. Success
states are prepared, signing, signed, broadcast_pending, broadcast_refused,
broadcast, cancelled. Proofs are keyed by input index and contain only
verified signature fields. The UI checks proofs before using positive
progress. Green means all applicable inputs for the wallet meet the trusted
script threshold with verified distinct signatures. Signers that already
returned a verified contribution are shown in requests. For multisig use
successive eligible signers until that threshold is met. The final fields
are set only once the transaction is finalizable. Change follows payment
outputs, in sorted source order. Payments to the same address are aggregated.

POST base/{request_id}/sign takes exactly intent_hash, transaction_hash,
wallet_id, node_id, signer_id. One pending request per wallet at a time.
A retry for the same signer does not enqueue a second request. After denial
or error choose another eligible signer or cancel and review anew.

POST base/{request_id}/send takes exactly intent_hash, transaction_hash,
node_id and final_hash (SHA256 of final raw bytes including witness).
Only valid after complete signatures and an explicit Send review. Queue a
separate local broadcast approval on the selected connected node. No node
switch or automatic repeat. A duplicate for that same node and exact bytes
returns its existing status. The `broadcast` object is null or contains
node_id, state (pending, complete, denied, error) and txid (null until the
Server verifies the selected node's exact final transaction receipt).
An uncertain broadcast must be reconciled on that node and is not retried
here. Cancellation is refused after Send is queued.

POST base/{request_id}/cancel takes exactly intent_hash and transaction_hash.
Late signer results cannot revive it. A delivered request may still need to
be dismissed on the signer. Cancel is idempotent.

## Node-side proposal extension

Only nodes advertising `desktop_workflow_sign_v2` with `partial_signing`
receive these `sign_psbt_partial` proposals. Only nodes advertising
`desktop_workflow_send_v2` receive these `broadcast_transaction` proposals.
The latter is dispatched even without automatic_broadcast_v1 and MUST be
excluded from any automatic broadcast logic and displayed for local approval.
Both use the existing Agent exchange and result receipts. The existing
proposal includes one extra required `desktop_workflow` object:
```
{"version":2,"request_id":"<hex>","intent_hash":"<hex>",
 "transaction_hash":"<hex>","final_hash":null,
 "intent":{...exact POST prepare object...},"resolved":{...snapshot resolved...},
 "wallet_id":"<signing source resource, or null for broadcast>"}
```
The signer recomputes intent and transaction hashes and compares the exact
transaction_hash reference independently supplied from the originator's review.
The broadcasting user supplies the exact final_hash reference independently.
The signer/broadcaster decodes and validates pinned transaction bytes and
all prevouts against local trusted Core, compares actual inputs, ownership,
payments, fee contributions, change policy and supported output policies. Change ownership and the matching
internal script must be derived from local descriptors and confirmed by Core.
An installation that only verifies the current internal candidate may refuse a
reserved future change script until its local policy catches up.
Verify current unspent/maturity status, appropriate sequence and locktime,
and exact supported input signing policy. Require SIGHASH_ALL (or equivalent
Taproot SIGHASH_DEFAULT). Maximum spends require the source signer's complete
confirmed spendable set and zero source change. Reject unavailable trustworthy
facts, ambiguous ownership/change and unsupported policies. Check known
vault lock and policy locally. Use actual checked transaction details for
review, and repeat at approval. Verify final signatures and exact witness bytes
before local Send, use local mempool acceptance, and return the existing signed
receipt with the expected txid. No generic node command is added.

Desktop validates server responses before routing, checks the reviewed
destination scripts and amounts (including maximum resolution), fee bounds,
unsigned transaction binding and final signatures/bytes. The originating
Desktop labels Core-dependent facts provisional. Never accept a Server
summary as independent ownership, change or destination evidence.


Operational retention: the Server keeps complete workflow results while capacity
permits. Once the active storage bound is reached, settled records older than
an hour can be reduced to replay records. Reading or retrying a retired exact
request returns 410. An altered request with the same ID still conflicts.
An uncertain broadcast is never retired as settled or retried automatically.

## Build 39 conflict responses

The v2 route names, request schemas and successful response schemas are
unchanged. A rejected v2 operation whose state conflicts with the request
returns HTTP 409 with JSON `{"error":"<fixed diagnostic>","code":"<code>"}`.
Clients should check an allowlist of codes and render their own fixed copy.
A missing or unknown code retains the generic conflict behavior. An HTTP
409 is a rejection. It does not authorise a retry, a new funding plan, or
switching a signer or broadcast node automatically.

| Code | Recovery |
| --- | --- |
| `inputs_reserved` | A different review reserves an input. Resume the original local review if available and resolve it before preparing again. |
| `review_expired` | The signing window closed. Resolve previously dispatched approvals before preparing again. |
| `ownership_changed` | Check funding ownership and review again. |
| `signer_unavailable`, `broadcaster_unavailable` | Refresh eligible devices before selecting one. |
| `approval_pending`, `signatures_complete`, `funding_requirement_unavailable` | Read status again. |
| `change_cursor_conflict` | Reopen payment review and prepare explicitly. |
| `credentials_changed` | Sign in again. |
| `workflow_capacity` | Resolve outstanding workflows. |
| `review_id_conflict`, `binding_changed`, `signer_route_conflict`, `broadcast_route_conflict` | Treat the request as rejected and reconcile the original pinned review or route. |
| `cancel_unavailable`, `send_not_ready` | Read status before deciding on any further action. |

When a new review is successfully prepared, expired competing reviews with
no handed-off approvals, proof, signature or broadcast request are closed.
Any queued but never delivered approval is cancelled atomically. The prior
review remains pinned and returns its cancelled state or an HTTP 410 if
compacted. An expired review with a delivered approval remains reserved.
A fresh request must still independently pass current funding checks.

## Build 40 cancellation and replacement

An explicit fresh Prepare can replace an earlier preview in the same account
when the funding and payment intent is identical apart from the request ID and
the earlier preview never queued a signing approval. The Server validates live
funding again, then closes the old review in the same ledger commit as the new
one. The new review requires its own explicit approval. Different intents and
other accounts never qualify for this replacement.

The existing bound POST `/{request_id}/cancel` returns the existing success
snapshot with `state:"cancelled"` only when the cancellation can release the
reservation. The Server atomically stops any undelivered approvals before
release. A lost acknowledgement can be reconciled by authenticated status or
by retrying that exact cancellation. Closing a window is a local UI action
unless the Desktop sends an authenticated cancellation.

When capabilities report `transaction_workflow_unconfirmed_cancel: true`, a
Desktop with a submitted but unconfirmed Prepare can POST
`/{request_id}/cancel-unconfirmed` with exactly `{"intent_hash":"<64 hex>"}`.
Use the hash of the original reviewed intent including its original request ID.
This closes an already-prepared unsigned review, or durably records a
cancellation if Prepare has not committed yet. Successful acknowledgement is
exactly `{"state":"cancelled","request_id":"<32 hex>","intent_hash":"<64 hex>"}`.
Check both bindings client-side. Retry the same cancellation after an
interrupted response. The original Prepare cannot recreate that ID, even when
its funding check started before cancellation. A GET to an ID cancelled before
Prepare returns 410, and status 404 alone does not establish cancellation.

If an approval may have left the Server or a partial signature exists,
cancellation stops further dispatch and returns `cancellation_uncertain` (409).
The review and any late signer results stay recoverable. A replacement that
overlaps the held inputs then returns `inputs_held_for_approval` (409).
Fully signed or already submitted reviews still return `cancel_unavailable`
and keep their existing workflow and selected route. The earlier signed request
cannot be made harmless by a Core UTXO showing as unspent, by a timeout, or
by an ordinary decline after possible signing. These codes require fixed
Desktop copy and a route back to the original review. Keep the original review
and its pins on disconnect or failure. There is no forced release operation.

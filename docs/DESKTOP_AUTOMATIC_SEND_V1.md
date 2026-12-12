# Desktop automatic Send v1

## Discovery and explicit request

Wallet Server advertises `transaction_workflow_auto_send_version: 1` in
`GET /api/client/v1/capabilities`. A new Desktop must require this capability
for one-click Send. It must never fall back to the older manual approval
route.

Use the existing private v2 workflow namespace and the existing
OPAQUE-authenticated workspace, Host and Origin requirements. All endpoints
below are limited to the workflow creator.

- `GET /api/client/v2/transaction-workflow/<request_id>/automatic-broadcast-nodes`
  has no query or body. Returns
  `{"version":1,"nodes":[{"node_id":"<32 lowercase hex>","hostname":"..."}]}`.
  An unsigned, cancelled or held workflow returns no nodes. An existing Send
  stays on its original node. Ordinary exact-ID status still reports it.
- `POST /api/client/v2/transaction-workflow/<request_id>/send-automatic`
  has the same exact body as manual Send:
  `{"intent_hash":"<64 hex>","transaction_hash":"<64 hex>","final_hash":"<64 hex>","node_id":"<32 hex>"}`.
  All hashes are lowercase. `final_hash` is SHA-256 of the exact final raw
  transaction bytes. Call only after independently checking the final
  signatures and bytes and the user explicitly clicks Send. A successful
  response is the existing v2 exact-ID snapshot. Duplicate requests with the
  same binding and node return the same workflow. A different node or a
  competing manual/automatic route cannot replace it. Fetch status to
  reconcile uncertainty.

The original v2 manual Send and signer routes retain deployed behaviour.
Existing manual queue entries are not converted.

## Selected node handoff

The protected node advertises `desktop_workflow_auto_send_v1` in its
authenticated `/agent/v2/exchange`. A node needs current Core readiness and
the same funding monitors required for manual v2 Send. Wallet Server queues
nothing when signing completes. After explicit Send, Wallet Server sends
this one proposal only to the selected capable node:

```json
{
  "kind": "desktop_broadcast_raw_v1",
  "request_id": "<64 lowercase hex>",
  "chain": "main",
  "node_id": "<32 lowercase hex>",
  "raw_tx": "<lowercase hex finalized transaction, including witness>",
  "txid": "<64 lowercase hex>",
  "desktop_workflow": {
    "version": 2,
    "request_id": "<32 lowercase hex>",
    "intent_hash": "<64 lowercase hex>",
    "transaction_hash": "<64 lowercase hex>",
    "intent": {},
    "resolved": {},
    "wallet_id": null,
    "final_hash": "<64 lowercase hex>"
  }
}
```

`intent` and `resolved` are the existing v2 binding objects, with no schema
change. There is no PSBT in this relay proposal. `raw_tx` is at most
768 KiB of ASCII hex. The existing canonical digest of the complete proposal
is the approval request hash. The root `request_id` is a deterministic
transport identity. The worker must check its registered node ID, all
bindings, exact raw bytes and TXID, and independently check the pinned
unsigned transaction, prevouts, wallet policies, signatures, ownership,
outputs and fees using trusted local Core facts. It must run
`testmempoolaccept` before submitting the same raw bytes with
`sendrawtransaction`. No prompt, private-key operation or signing is part
of this proposal.

The first handoff is durable and occurs at most once. Undelivered proposals
expire five minutes after enqueue. After a handoff, Wallet Server does not
reissue the proposal on polling, reconnect or repeated Send. The node must
durably fence execution and reconcile an uncertain local outcome through
read-only exact-byte evidence without submitting a second time. If
a reply is lost before the node receives the proposal, the workflow remains
unconfirmed. No release, fallback, substitution or automatic retry follows.

## Result

Use the existing `broadcast_result` outbox item with
`{"request_hash":"<proposal digest>","status":"broadcast","txid":"<64 hex>"}`
on known success, or the existing `denied` / `error` shape on definitive
refusal. A raw Send refusal may also include the pinned TXID. The Server
checks it when present and never exposes it as a verified receipt.
When the worker is uncertain, retain the local attempt and only
report success once Core independently returns the exact transaction bytes.
Result retries resend the receipt, never the transaction. Wallet Server
checks the selected node, request binding and exact full raw transaction
against Core before returning the verified TXID through v2 status. Keep
the pending row until that confirmation. No new generic node RPC is used.

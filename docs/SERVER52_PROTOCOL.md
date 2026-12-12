# Wallet Server Build 52 pending attempt deletion

Authenticated Desktop capabilities advertises `pending_attempt_delete_v1:true`.

`POST /api/client/v2/transaction-workflow/delete-pending` uses the current
OPAQUE Wallet session over the existing Desktop transport. Send JSON
`{"request_id":"<32 lowercase hex immutable attempt ID>"}` and expect HTTP
200 `{"version":1,"deleted":"<same ID>"}`. Retry the exact ID after a lost
reply. A repeated deletion in the same account succeeds. Unavailable or foreign
IDs are indistinguishable (404). A verified completed broadcast returns 409
so its recorded history stays intact. Unauthenticated requests retain the
normal private API rejection. The action needs no display number, transaction
payload, template data, confirmation field, or signer approval.

Use the endpoint directly from Delete Transaction for server-backed attempts,
without using cancel_safe, a signer status check, or the legacy cancel action
as an eligibility gate. After success remove the exact local pending checkpoint
and review cache, and return to Stage 1 if no other attempt is open. Retain
saved templates and any other pending attempts. Purely local drafts may be
deleted locally if never sent to the Server. An attempt with uncertain
preparation must use the immutable Server ID and existing unconfirmed-prepare
reconciliation when its Server row is absent. Prior Servers lack the new
capability. Desktop 37 uses the legacy cancellation gate and needs an update.

The atomic Server transition deletes the workflow and queued approval payloads
and releases its input reservation. An ID-only replay fence and, if delivery
was possible, opaque withdrawal records prevent the same attempt being
recreated or an old approval hash being attached to later work. They contain
no draft, template, unsigned or signed transaction, address, amount, input,
intent hash or recoverable copy. The change-address cursor stays monotonic
so an address previously shown for review is never returned to the pool.
This operation cannot revoke Bitcoin signatures or on-chain transactions.

## Protected node withdrawal

A worker supporting durable withdrawal advertises `desktop_workflow_withdraw_v1`
in the existing authenticated Agent exchange. The Server may send
`{"kind":"desktop_workflow_withdraw","version":1,"request_hash":"<64 lowercase hex approval hash>"}`
only to the original node. Treat it as a control message. Never present an
approval or start signing or broadcasting in response. Persist the exact hash
as withdrawn and remove the matching queued pending approval and unsent
result, if present, using the protected approval store's existing mutation
lock. Reject late duplicate proposals and local approval attempts for that
hash. Keep actual signed or broadcast history and stop retrying delivery to
the deleted Server attempt. A worker may already have taken an action before
seeing the withdrawal. After persisting the fence, acknowledge with existing
Agent outbox item kind `desktop_workflow_withdrawn`, payload
`{"request_hash":"<same hash>"}`. Retries are idempotent. The Server can clear
delivery-pending metadata after the receipt. Older workers never receive an
unknown proposal. They cannot withdraw their local queue through this protocol.
Late results never change wallet/workflow state or authorise further work.

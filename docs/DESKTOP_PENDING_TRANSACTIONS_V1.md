# Desktop pending transaction requests v1

Wallet Server advertises `transaction_workflow_index_version: 1`.
Use the existing OPAQUE-authenticated Desktop workspace and the same
loopback Host and Origin checks as workflow v2.

**GET /api/client/v2/transaction-workflow/pending** has no query or body.
It returns `{"version":1,"server_id":"<64 hex>","workflows":[...]}`.
Only rows authored under the authenticated account on this Server appear.
The index covers persisted Server work after explicit Prepare. Any unsent
local diagram, local labels, template names and display numbering are
Desktop-only and must never be sent to the index. Merge by `request_id`.
Closed full records may stay visible until compacted. At most 24 rows.

Each row has exactly these fields.

```json
{
  "request_id": "<32 hex>",
  "state": "prepared",
  "expires_utc": "2026-12-03T19:30:00Z",
  "cancel_safe": true,
  "cancellation_requested": false,
  "signing": [],
  "signing_incomplete": false,
  "broadcast": null
}
```

`state` uses the existing workflow-v2 states. A prepared row with no
routes has an empty `signing` array. Each signing route is
`{"request_hash":"<64 hex>","node_id":"<32 hex>","state":"pending",
"handed_off":false}`. The route state is pending, complete, denied, error
or cancelled. `handed_off:true` means the Server durably included the
request in an outgoing Agent response. This does not prove local receipt.
`complete` means the Server verified a signature contribution on that
route. Use existing exact-ID status and independent Desktop proof checks
for green wallet progress and Send enablement. A refusal or transport
uncertainty is not a successful signature. No extra signer polling is
caused by the index. The index includes up to the latest 256 signing
routes per workflow. `signing_incomplete` flags a missing or omitted
route. Use exact-ID status to review details.

If present, broadcast is
`{"node_id":"<32 hex>","state":"pending","handed_off":false,"txid":null}`.
Its state is pending, complete, denied or error. A TXID appears only with
the existing selected-node verified broadcast receipt. `handed_off` may
be null if the transport record is unavailable. The index excludes
payment details, inputs, recipients, amounts, PSBTs, proof material, signing
wallet names and template names. The Desktop must not use it to construct or
reconstruct sign or broadcast requests.

**POST /api/client/v2/transaction-workflow/cancel-group** accepts exactly
`{"confirmed":true,"request_ids":["<32 hex>", ...]}`, with 1–24 distinct
IDs and no query. Return `{"version":1,"cancelled":["<32 hex>", ...]}`
in requested order after a single durable commit. All selected records
must belong to the authenticated creator and be safe to close. Queued but
never handed-off approvals are withdrawn. Any possibly delivered approval,
signature, unknown outcome or Send prevents the whole group from changing
and returns HTTP 409 with `code:"group_cancel_unsafe"`. IDs outside the
account or unavailable records return 404 without disclosing why.
A retry of the same accepted selection is idempotent while those records
are retained. Nothing is deleted. Re-read the index after an interrupted
reply or conflict. Existing bound single-review cancellation, exact-ID
review, signing and Send routes remain available.

## Diagnostic references

Calculate diagnostic references locally from existing identifiers. They are
for log correlation only and must never be used to authorise or route a
request.

- Workflow reference is the first 16 lowercase hex characters of SHA-256
  over ASCII `wallaby-workflow-diagnostic-v1/` followed by the exact
  32-character lowercase-hex workflow request ID.
- Approval reference is the first 16 lowercase hex characters of SHA-256
  over ASCII `wallaby-approval-diagnostic-v1/` followed by the exact
  64-character lowercase-hex Server approval request hash.

Server logs link the two references at queue, retry, handoff and result
processing. Handoff means the approval was durably selected for the Agent
response. A result accepted event means the receipt was committed and an
acknowledgement prepared. Server can record HTTP interruptions and Agent
registration or expiry. SSH exit status and whether a local review was
opened by the user or by a refresh are visible on the Desktop side.

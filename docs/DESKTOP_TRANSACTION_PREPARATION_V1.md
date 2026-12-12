# Desktop Transaction Preparation API v1

The authenticated Wallet Server application API exposes this independent resource at
`/api/client/v1/transaction-preparation`. Use the OPAQUE workspace session token
and the existing protected transport. IDs and authorization come from the session.
All responses are JSON with no-store. An older Server returns JSON 404. Desktop
must keep the feature unavailable on missing support and must not use legacy
Builder APIs as a fallback. A supporting Server adds
`transaction_preparation_version: 1` to the authenticated
`GET /api/client/v1/capabilities` response.

Desktop calls this resource only after explicit disclosure and local review on
Next. Opening, editing, saving, closing and restoring a draft never call it.
The Server retains the reviewed transaction and signing history in a separate
account-scoped workflow. No diagram, draft ID, card locations, or template
references are accepted.

## Supported intent

The originating Desktop may have no local Bitcoin node. It may rely on Server
wallet and routing data to review a provisional payment intent. It must say
that the proposal is provisional and that a node-connected signer independently
verifies and approves it. Require disclosure before the POST. The originator
checks binding and exact reviewed payments and fees against the returned bytes,
but never treats Server prevout amounts, ownership or change claims as verified.

The first interoperable subset is Bitcoin mainnet, one confirmed native P2WPKH
wallet, fixed payments, native P2WPKH wallet change, version 2, sequence 4294967293
on every input and locktime 0. Payment outputs may be P2WPKH or P2PKH.
P2WSH inputs/outputs, vault policies, multisig and maximum are unsupported.

POST the following exact shape to the collection:

```json
{
  "request_id": "32 lowercase random hex",
  "network": "main",
  "wallet_id": "canonical sending resource ID",
  "inputs": null,
  "payments": [{"script": "lowercase scriptPubKey hex", "sats": 100000}],
  "change": "auto",
  "fee_sats": 250
}
```

Use `inputs: null` and `change: "auto"` to ask the Server to select confirmed
inputs and provisional wallet change. This is the normal no-local-node path.
The alternate exact-input mode accepts `inputs: [{"txid":"64 lowercase hex",
"vout":0}]` and either null change or `{"script":"lowercase hex","sats":20000,
"index":0}`. An input list or a payment list contains 1–32 entries.
Amounts are JSON integers in sats, with a 546 sat minimum per output. The exact
fee must cover the conservative signed size at 1 sat/vB, and must not exceed
1,000,000 sats, 10% of the payments, or 100 sats per unsigned byte.
Scripts may not repeat. Input order and payment order are the submitted order;
change, if present, is last. The fee is exactly input value minus output value.
Use the same request ID after a lost reply. Exact retries return the same
proposal. The same ID with altered intent returns 409, including after
cancellation. Send a new ID only for a new explicitly reviewed intent.

Response for POST and GET /{request_id}:

```json
{
  "version": 1, "server_id": "OPAQUE server ID", "request_id": "submitted ID",
  "intent_hash": "SHA256 of the canonical request JSON",
  "transaction_hash": "SHA256 of the raw unsigned non-witness transaction",
  "psbt": "standard base64 PSBT v0",
  "resolved": {"inputs": [{"txid": "64 lowercase hex", "vout": 0}], "change": null},
  "state": "prepared",
  "signers": [{"node_id": "32 lowercase hex", "signer_id": "64 lowercase hex", "hostname": "display label"}],
  "signed_psbt": null, "signed_transaction": null
}
```

Canonical intent JSON uses UTF-8, lexicographically sorted object keys and no
whitespace outside strings (Python json.dumps with sort_keys=True,
separators=(',', ':'), ensure_ascii=True). The shape only permits ASCII fields.
States: prepared, awaiting_signature, signed, cancelled. The signed fields
are filled only in signed state. Signed transaction is raw hex; the final PSBT
is standard base64. Server PSBT byte and response limits apply.

## Verification and signer routing

Before asking for a signature, the originating Desktop matches the request
and intent hash against its local review. Decode and pin the exact unsigned
transaction. Verify version, ordered outpoints (against explicit input intent
if supplied; always against the resolved list), sequence, locktime, exact
payment scripts and amounts, output count and claimed change structure. Check
the fee calculation from the supplied prevout bytes provisionally and bound it
using the reviewed integer fee. Never label the spendability, ownership or
change facts independently verified on a no-node machine.

POST /{request_id}/sign with exactly intent_hash, transaction_hash, node_id and
signer_id from that proposal. Server checks both hashes, rechecks current funds
and change policy, and routes the pinned PSBT. The response is the same
proposal shape. It does not indicate an Agent signature. Use GET for results.

### Node-connected Desktop signer contract

Only a signer that implements all checks below may advertise Agent capability
`desktop_preparation_sign_v1` alongside `partial_signing`. Older Agents are
not eligible. The existing `sign_psbt_partial` proposal carries an additional
required `desktop_review` object for this capability. Its exact fields are
`version: 1`, `intent_hash`, `transaction_hash`, `inputs`, `payments`,
`change`, and `fee_sats`. The inputs, payment list and change are the resolved
exact-input form. The normal Agent proposal identity hashes the entire proposal.
Do not accept this extension through a signer that ignores it.

The node-connected signer requires the right chain and live Core facts for
every input. Check each raw previous transaction's ID, script and amount
against locally trusted Core and compare to any supplied PSBT prevout.
Check each input is currently confirmed, unspent, native P2WPKH and owned by
the selected local signing wallet; reject immature or unknown input facts.
Require version 2, all sequences 4294967293 and locktime 0; compare exact ordered
outpoints, payments and optional change against the proposal, and verify the
hash of the unsigned transaction bytes. Check any claimed change is internal
to this same selected wallet through local Core and verify its script, amount
and derivation index locally. Recompute the fee from local prevout values,
enforce reviewed fee and local fee limits. Refuse vault, multisig, maximum,
unsupported inputs and signing metadata that changes meaning. Sign only
SIGHASH_ALL. Show the actual checked destinations, amounts, verified change
and fee, and have the user compare the recipients and other intent details
with their independently confirmed payment plan. Require the user to supply the 64-hex
transaction_hash reference independently received from the requester's reviewed
Desktop, not read from the signer proposal. Refuse a mismatch. Matching a Server claim does
not itself confirm the user's intent. Repeat the checks immediately before
signing and require the existing independent local approval.

The final signed data is checked on the Server with the existing signature
validators against the pinned transaction. Desktop also verifies that signed
PSBT and final transaction keep the exact pinned inputs, outputs, version,
sequence and locktime. An Agent denial/error returns to prepared with no
eligible signers on that proposal. Retry the same routing request idempotently;
to deliberately try again after denial, cancel and submit a fresh review and ID.
The Server limits new sign routing to 15 minutes after preparation. Signed
transactions cannot be cancelled through this resource.

POST /{request_id}/cancel takes exactly intent_hash and transaction_hash and
returns the cancelled proposal. Cancellation is idempotent. Late Agent receipts
cannot revive or change a cancelled proposal. A previously delivered request may
still need to be dismissed locally. No automatic signing is used.

This namespace does not broadcast. Its signed result is available for local
verification. A broadcast step requires a separate approved flow and is not
advertised by this version. No legacy workspace, job, draft or template is read
or written by this resource. Portable profile exports exclude these approval
requests. Restoring an archive on the same Server retains the existing
request IDs and signed results locally and closes outstanding preparations.

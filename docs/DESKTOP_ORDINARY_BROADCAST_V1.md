# Desktop Send using a separate ordinary broadcast node

Wallet Server V1 Build 43 extends the existing automatic Send v1 contract.
Desktop Build 28 uses the same authenticated capability
`transaction_workflow_auto_send_version: 1` and the same v2
`automatic-broadcast-nodes`, `send-automatic` and exact-ID status shapes.
No Desktop protocol change is required to select ordinary nodes.

An ordinary broadcaster is a unique, currently connected mainnet node advertising the existing `automatic_broadcast_v1` capability
and the existing authenticated read-only `getrawtransaction` method. It
does not need a signing role, wallet inventory, funding monitors, or the
Desktop automatic Send capability. Prior signing neither qualifies nor
disqualifies a node. A behind-but-reachable ordinary node still appears and
lets Core preflight decide whether it can submit. A node with an eligible raw route can
still use the existing raw proposal. The selected route is pinned at
explicit Send and does not switch if readiness or capabilities change.

When routing via the ordinary transport, Wallet Server uses the deployed
`broadcast_transaction` exchange proposal with exactly `kind`,
`request_id`, `chain`, `psbt`, and `txid`. It sends the already-complete,
locally signed PSBT whose independently verified final serialization matches
the Desktop's pinned final hash. There is no `desktop_workflow` field on
this wire proposal. The existing ordinary protected Agent/worker converts
that finalized envelope to raw bytes, runs Core preflight, and submits the
same raw transaction. Bitcoin Core does not receive the PSBT as the send
payload. The wire proposal never joins the legacy browser or manual Desktop
queue. No RPC write method is added.

Server stores the Desktop workflow owner, exact pinned final hash, selected
node, approval digest and one-time handoff in its private workflow ledger.
The ordinary node returns its existing `broadcast_result` outbox receipt.
Server accepts a success only on the selected handoff and after
`getrawtransaction` from that selected node returns the exact finalized
serialization, including witness. A reported TXID alone is insufficient.
An inability to obtain exact readback leaves the workflow unverified.
If an ordinary worker reports uncertainty as an error, the workflow remains
pinned and inactive for resubmission. Neither an offline node nor a
definitive or uncertain refusal changes the chosen node or queues another
send. Unhanded automatic Send attempts still expire after five minutes.

Both automatic transport choices require a unique connected node with
fresh mainnet status and exact readback support at discovery and enqueue.
The raw route still requires a synchronised node because that protected
worker independently requires synchronised Core for its additional wallet
checks. The Server checks the requirements of the chosen transport again
before handoff. The original manual and browser selectors are unaffected.

# Wallet Server Build 53 Stage 3 preparation

Desktop v2 prepare keeps its current request, response and PSBT formats. The
Server supplies fixed typed HTTP 409 reasons for operational failures. Older
Desktop clients may display their generic conflict text. Updated clients can
display the following fixed messages and allow a fresh preparation attempt
after correcting the issue:

- `funding_node_unavailable` — Connect a synchronised Bitcoin node that holds the funding wallet's monitor.
- `funding_policy_unavailable` — Connected nodes could not verify the funding wallet's current public policies. Check the wallet monitors and run discovery.
- `funding_view_changed` — Current node data changed or disagrees. Refresh the funding view and review the payment again.
- `funding_inputs_unavailable` — A selected input is no longer confirmed and unspent. Refresh balances and review the payment again.
- `funding_parent_unavailable` — A selected input's previous transaction is unavailable. Connect a node that retains that wallet transaction.
- `funding_change_unavailable` — The current public change policy could not be verified. Refresh the funding wallet and retry.
- `funding_plan_invalid` — The payment could not be funded with confirmed spendable outputs under the reviewed fee and change limits.
- `review_destination_changed` — The receiving address or vault policy changed or could not be verified. Review the destination again.
- `review_ownership_required` — Confirm ownership for the selected funding wallet before preparing.
- `review_invalid` — The reviewed payment or fee fields were invalid. Reopen the payment diagram and review it again.

These responses are synchronous refusals before a new preparation is persisted.
Keep the original independent node-connected signing checks and pinned
transaction/approval workflow. Funding uses scoped fresh Core evidence and
fetches raw wallet transactions only for selected inputs. The existing
Desktop and protected signer parsers require a transaction-ID-bound full
previous transaction in the PSBT for each selected input. There is no
witness-only or stale-balance fallback in this build.

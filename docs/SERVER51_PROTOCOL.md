# Wallet Server Build 51 remote diagnostics

Check `remote_client_logs_policy:"authenticated_peers"` on the authenticated
Desktop capabilities response or the Agent health response. The existing
`remote_client_logs_version:1` and `remote_client_logs_node_version:1` fields
remain. The requester role field `remote_client_logs_admin` is removed. If
the policy is absent, this release's Desktop should report that automatic
sharing needs an updated Wallet Server.

Once the authenticated Desktop or protected node registers verified
installation presence on a supporting Server, always include
`remote_logs_version:1` in its signed presence proof. This is transport
capability advertisement. It has no grant, role or local setting behind it.
Start polling automatically on compatible connections, including a signed-out
Desktop's protected node worker. Node verification uses the existing unique
Agent bearer over the protected Agent connection plus signed node presence.
Bare RPC, advisory version headers and unsigned presence are ineligible.

A signed-in OPAQUE Wallet user on a verified Desktop connection can request
from any other online compatible device attached to that Server, regardless
of account. Both request and response are tied to the original authenticated
connections and device presence. The Server excludes the requester's own
installation even across multiple accounts or connection roles. For an
installation with multiple compatible online channels, the newest registered
channel receives new requests. An existing request never moves to another
channel. Offline devices and requests belonging to another session or Server
are unavailable.

HTTP endpoints and payloads stay at v1. On `POST /api/client/v1/remote-logs`,
use the regular `X-Session-Token` and JSON objects with these actions:

- `{"action":"targets"}` returns `{"version":1,"targets":[{"device_id":"desktop-…","hostname":"…"}]}`.
- `{"action":"start","device_id":"desktop-…"}` returns `request_id`,
  `status:"pending"`, and `expires_in_seconds`.
- `{"action":"result","request_id":"…"}` returns `status:"pending"` or
  `status:"ready"` with `text` once.
- `{"action":"poll"}` returns `{"requests":[{"request_id":"…","expires_in_seconds":N}]}`,
  each request delivered once to the selected connection.
- `{"action":"submit","request_id":"…","events":[{"operation":"reconnect","outcome":"restored"}]}`
  accepts an allowlisted event batch once. The protected Agent endpoint
  `POST /agent/v1/remote-logs` (Agent headers and Bearer) supports only poll
  and submit. Compatibility markers do not grant RPC or any other authority.

The existing limits remain 60 seconds per request, 32 outstanding/recent
requests total, 64 KiB request bodies and 256 fixed-vocabulary events per
response. The requester receives just the fixed redacted event projection.
HTTP 403 means authentication or authorization failed, 409 means the device
or request is unavailable, and 429 means the relay is at its request limit.
Earlier clients may omit the capability or depend on the removed role field.
Such clients may require updating for automatic sharing even when they remain
visible in Clients. No transaction denial or signing protocol changes.

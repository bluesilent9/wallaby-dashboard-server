# Wallaby Wallet Server 48 remote diagnostics v1

Install Server before the paired Desktop. The existing /api/logs and local downloads are independent. No files, filenames, shell commands or free-form text cross this API. Remote downloads are a separate intentionally redacted view.

## Transport and presence

Same pinned Wallet SSH tunnel, loopback Host, exactly one current OPAQUE X-Session-Token, no Origin, query or transfer encoding. Authenticated GET /api/client/v1/capabilities advertises `remote_client_logs_version:1`, optionally `remote_client_logs_admin:true` for a configured admin. Existing presence challenges and device key remain unchanged. To opt a signed-in Desktop into remote diagnostics, sign the usual registration proof with an extra exact field `remote_logs_version:1` inside the signed message. A node-only registration cannot opt in. Older clients omit the field. Minimal pre-login version is provided in existing POST /api/session, as `server_version` (e.g. "1.0.0~dev48") and `server_build` (e.g. 48), also in authenticated capabilities and Agent health. This discloses no device or account inventory.

## Requests

All operations at `POST /api/client/v1/remote-logs` with length-delimited JSON, maximum 65536 bytes. Call after presence proof. Existing Desktop session token plus verified device registration identifies the caller. Admin grant comes exclusively from the locally administered, root-owned `/etc/wallaby-wallet-server/remote-log-admins.json` configuration, schema `{"version":1,"server_id":"<64 hex OPAQUE ID>","users":["<32 hex Wallet account ID>"]}`. Missing/invalid config disables downloads. Grants do not travel in portable profiles. Same hostname never conveys authority.

| Request object | Response when HTTP 200 |
| --- | --- |
| `{"action":"targets"}` | `{"version":1,"targets":[{"device_id":"desktop-…","hostname":"…"}]}`. Nonadmins get 403. Desktop labels each row "Download [hostname] logs". Use the ID for routing and to disambiguate names. |
| `{"action":"start","device_id":"desktop-…"}` | `{"request_id":"<32 hex>","status":"pending","expires_in_seconds":60}`. Only administrators can start. Excludes every session on their own installation. |
| `{"action":"poll"}` | `{"requests":[{"request_id":"…","expires_in_seconds":59},…]}` for this exact target session. One delivery per request. Poll every 3–5 seconds when signed in and opted in. |
| `{"action":"submit","request_id":"…","events":[{"operation":"reconnect","outcome":"restored"},…]}` | `{"status":"accepted"}`. Only the selected active target session can submit, once after delivery. Empty list valid. |
| `{"action":"result","request_id":"…"}` | `{"status":"pending"}`, then once `{"status":"ready","text":"…"}`. Only the exact active requester session with current admin grant can consume it. Use a locally generated filename. |

Only use synthetic or allowlisted projected app events for submit. Each event contains exactly operation and outcome. Operations `prepare,status,sign,send,cancel,first_review,review_again,local_sign,local_broadcast,sign_delivery,broadcast_delivery,pending,reconnect,poll`. Outcomes `queued,requested,acknowledged,confirmed,refused,unconfirmed,changed,restored,started`. Maximum 256 events. Drop free text, timestamps, identifiers, references, error detail, amounts, addresses and arbitrary fields before submission. Server rejects unknown fields and reconstructs text only from the fixed vocabulary. Requests expire after 60 seconds regardless of state. Logout, expiry, unsupported registration or offline presence cancels access. HTTP 400 invalid format, 403 unauthorized, 409 offline, expired, already used or unrelated request, 429 capacity. Results and queues exist only in memory. A lost response never grants a second retrieval.

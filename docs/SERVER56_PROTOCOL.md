# Server 56 / Desktop guest Mempool and diagnostics v1

Use the existing SSH Wallet Server tunnel and its pinned host identity. Wallet Server
advertises `trusted_device_guest_version: 1` in POST /api/session and logged-in
GET /api/client/v1/capabilities. Bootstrap advertises support only and is not a grant.
All new requests below are JSON POST, exact paths without query, loopback Host,
`X-Wallaby-Request: 1`, no Origin. Never expose these routes or tokens to the webview.

POST /api/client/v1/device-guest
- `{"action":"enroll"}`, X-Session-Token required, after successful authenticated Desktop
  installation presence registration (same session and registered Ed25519 key). Response
  `{"version":1,"device_id":"desktop-…"}`. Enrollment persists until the account's
  credentials change or the profile is replaced. Re-enroll through the current session.
- `{"action":"challenge","device_id":"desktop-…"}`, no account session. Response
  `{"version":1,"message":{"protocol":"wallaby-device-guest","version":1,"device_id":"desktop-…","challenge":"<64 lowercase hex>"},"namespace":"wallaby-wallet-device-guest-v1","expires_in_seconds":30}`.
  The protected side signs that exact message with the same Ed25519 key used to register
  Desktop presence (canonical JSON and SSH signature as in existing client presence).
- `{"action":"prove","proof":{"message":<exact challenge>,"public_key":…,"signature":…}}`.
  Returns `{"version":1,"guest_token":"…","expires_in_seconds":900}`. Challenges
  are single-use. Guest tokens stay in protected process memory, never in URLs.
  Re-challenge on expiry/reconnect. Normal account sign-out does not revoke guest enrollment.

POST /api/client/v1/device-guest/mempool with Authorization: Bearer <guest_token>.
Body exactly `{"action":"snapshot"}` or `{"action":"track","txid":"<64 hex>"}`.
Snapshot is the existing public fee/block shape, limited to fee estimates and public
mempool/chain fields. Track has the existing txid / status / optional block_height /
block_hash response. Upstream failures are 503 with safe bounded text. No force-refresh,
arbitrary lookup, address search, wallet or generic RPC access. A rate limit replies 429.

POST /api/client/v1/device-guest/logs with Authorization: Bearer <guest_token>.
Body exactly `{}`; returns `{"version":1,"text":"…"}` with bounded redacted Server
operational events only. No raw Server log or other client/account logs in guest scope.
A client must enroll once while signed in before signed-out use. A legacy server without
the capability falls back to local Core or unavailable while signed out, and retains
existing signed-in behaviour.

Remote Client ZIP assembly stays on the requesting Desktop. Use existing authenticated
POST /api/client/v1/remote-logs (targets/start/poll/submit/result). Collect the starting
device list once, run one start per stable device ID, poll each returned request and
include the local export exactly once. The requesting device is excluded by Server.
Targets that leave or fail must appear in the Desktop ZIP manifest as unavailable;
retain successful peer results. Server 56 additionally supports `{"action":"collect_result",
"request_id":"<request ID>"}` like result but with terminal `status: "unavailable"`
when that request's target disconnects and `status: "expired"` within the bounded
terminal status window. The original result response remains compatible. Keep
retrying pending only within expires_in_seconds; if a peer never responds or its
record is gone, record that outcome and finish the partial archive.

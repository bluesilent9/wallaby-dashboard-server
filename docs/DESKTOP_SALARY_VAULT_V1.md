# Wallet Server encrypted Salary Builder plan v1

## Capability and scope

`GET /api/client/v1/capabilities` adds `salary_vault_version: 1`.
All endpoints below use the existing loopback Host and Origin checks,
`X-Session-Token`, a logged-in OPAQUE session for its current credential
generation, and no-store responses. No request accepts an account ID.
Use exact paths without query strings. JSON rejects duplicate fields.

## Get and save

**GET /api/client/v1/salary-vault** has no body and returns HTTP 200 with:

```json
{"version":1,"server_id":"<64 lower hex>","revision":0,"envelope":null,"legacy_revision":null,"recovery_required":false}
```

`revision` is zero when absent, otherwise a positive safe integer.
`legacy_revision` is null unless this account has a started legacy plan
and no encrypted plan. It comes from the existing record and never
contains plan inputs. `recovery_required` identifies an existing
envelope last written for a previous credential generation.

**POST /api/client/v1/salary-vault** accepts exactly:

```json
{"action":"save","expected_revision":0,"legacy_revision":null,"envelope":{"vault_id":"<32 lower hex>","wrap":{"salt":"<b64url>","nonce":"<b64url>","ciphertext":"<b64url>"},"data":{"nonce":"<b64url>","ciphertext":"<b64url>"}}}
```

Return the same snapshot schema as GET with revision incremented by one.
After migration, `legacy_revision` is null. When it is non-null in GET,
the first write must supply that exact legacy revision after migrating
the old data. Existing normal writes keep the same vault ID and wrap,
and replace the encrypted data. Use unpadded canonical base64url. Salts
and nonces decode to 16 and 24 bytes respectively; wrap ciphertext to 48
bytes and data ciphertext to 18–1,048,592 bytes. JSON body at most
1,440,000 bytes. No action deletes the record or sets its envelope to null.

A stale revision, blocked generation, or legacy revision mismatch produces
409. Re-read after a failed or lost reply and compare the saved envelope
before retrying. 401/403 are authentication failures, 400 invalid fields,
413 over size, 428 fresh password proof required, 503 unavailable or
malformed stored data. Only explicit, freshly authenticated recovery can
replace a mismatched-generation envelope, and storage outages are not
evidence of key loss.

## One-time migration

**POST /api/client/v1/salary-vault/migrate** accepts exactly
`{"expected_revision":0,"legacy_revision":<integer>}`. It requires an
OPAQUE password proof less than 120 seconds old. It returns
`{"version":1,"server_id":"<64 lower hex>","legacy_revision":<integer>,"inputs":{...}}`.
The inputs are the saved legacy Salary Builder input object, not a
server-calculated result. The client reads this only for migration and
immediately encrypts it before POSTing `save`. Retrying a migration read
before replacement is safe. A successful encrypted save permanently makes
the legacy record unavailable through the migration endpoint. The old
legacy file is not modified as part of the signed-in API operation.

## Cryptography and recovery

Reuse the template vault's Argon2id and XChaCha20-Poly1305 sizes. New
random 32-byte salary data key, independent of templates. Argon2id costs
are length 32, iterations 3, lanes 4, memory 65536 KiB, associated data
ASCII `Wallaby Desktop Salary Vault v1`. AEAD associated data is ASCII
`wallaby-desktop-salary-vault/v1/<server_id>/<user_id>/<vault_id>/<purpose>`
where purpose is `wrap` or `data`. The plaintext for `data` is
UTF-8 JSON chosen by the Desktop (the Server never interprets it).

With `recovery_required:true`, a fresh OPAQUE login and current revision
allow an explicit POST with the same shape and action `rewrap` or
`replace`, and `legacy_revision:null`. Rewrap retains the existing ID
and exact data ciphertext and changes the wrap with fresh salt (client
must first recover the old key). Replace requires explicit local user
confirmation of unrecoverable key loss, a new ID, wrap and data ciphertext.
The Server can verify the changed credential generation and fresh login,
not decryptability. Never replace after a timeout, unauthenticated reply,
or revision conflict. Same-generation recovery replacement is disallowed.

## Normal password change

The existing authenticated `/api/client/v1/template-vault/password/{begin,prove,commit}`
protocol is unchanged except for an optional top-level field `salary_plan` in
the **commit request**. For an existing salary plan this is required and
has exactly `{"expected_revision":<integer>,"wrap":{...}}` using its new
password wrap and fresh salt. When there is no salary plan omit the field
or send null. The salary ID and data ciphertext stay exactly as stored;
only its wrap, credential binding and revision change. Account credential,
salary plan and existing template vault are committed atomically. An older
client omitting this field receives 409 if a salary plan exists. No
password change, salary update, or template update occurs on conflict.
The commit response keeps the existing template-vault snapshot schema.
Read the salary snapshot after a successful commit. Administrator reset
keeps all encrypted data, requiring recovery or explicitly confirmed
replacement of just the salary plan associated with that account.

## Read-only calculation inputs

Retain authenticated **GET /api/salary/context** with no plan body. It
returns `user, users, timezone, next_year, start, end, financial_year,
wallets, price_aud, valuation_utc, tax_tables`. The date and currency
values use the existing Server format. `wallets` is the confirmed
balance catalog, including existing lot/acquisition fields, with stable
`id`, `owner_id`, `smsf`, `external` and display `name`. A missing
verified balance catalog returns 400. `tax_tables` is the response
from **GET /api/salary/tax-tables** with `data, refreshing, error, cached`;
`data` is null or the existing official tables document with
`schema:1, checked_utc, tables, offset`. Each table has
`year, until, source, brackets`; each offset band has
`lower, upper, base, rate`. An optional `?refresh=1` on the tax-tables
endpoint requests the existing coalesced public official-data refresh.

Use **GET /api/client/v1/transaction-preview-inputs** for confirmed UTXO
fee inputs, subject to its existing freshness contract. Desktop computes
salary and first-payday funding locally and saves any resulting template
through the existing encrypted template vault. Server removes
`/api/salary` and the legacy salary POST endpoints, including
`calculate`, `template`, `start`, `save`, and `reset`.

Desktop may vendor the GPL-licensed pure calculation routines from
Server 43 with the original licence notices. The reusable entry points
are `salary_planning.clean_inputs/evaluate` and
`salary_funding.funding_preview`; use the pure functions and dependent
tax/graph/fee helpers, not `salary_funding.calculate` or the Server
session/storage wrappers. Preserve decimal arithmetic and stub or
replace Server-only module loading with local imports.

A legacy migration save must follow the explicit migration read on the
same freshly authenticated session. Browser-free account enrolment can
use the existing OPAQUE protocol over a verified SSH tunnel. The Server
package includes `enroll_wallet_account.py` to run on the trusted client
from an extracted copy of the package. It sends only OPAQUE wire messages
to Wallet Server. It can create the first user on an empty family profile
or enroll a selected existing account that has no credential.

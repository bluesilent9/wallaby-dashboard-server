# Bitaroo verification in Server 59 and Desktop 47

The existing authenticated GET and POST /api/bitaroo/sync remain owner-scoped.
GET includes verification_version: 1. Each account includes history_details
(a list of safe explanatory lines) and verification with financial_year,
due, status and details. API connection state and the annual check are separate.

The existing files upload retains its bootstrap/import behavior. Send verify:true
with kind, files and timezone to compare the parsed AUD/BTC statement pair with
stored records. The request can include an API key change. Verification itself
never replaces stored records. The response contains verification_result with
status (verified, discrepancy or partial) and an array of detail strings.
The most recent upload result is shown next to the annual status in the
Desktop hover window. Only a complete matched verification for the just-ended
Sydney financial year clears its check. No PDF filenames or raw records are
included in status or activity diagnostics.

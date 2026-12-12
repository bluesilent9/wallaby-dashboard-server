# Build 33 current sync regression suite

Run `PYTHONDONTWRITEBYTECODE=1 python3 tests/run_current_sync.py` from the source root. Set `WALLABY_AGENT_HINT_SOURCE` to the current Agent 103 `src` directory to exercise actual Agent handling of the Server snapshot in a separate temporary process.

The selected suite covers live-source advisory snapshots, local-only denial, disconnect/reconnect, saved hint validation, and Agent-owned sync boundaries, per-Agent preservation withdrawal, explicit lifecycle and preserved records, profile archives, statements, identities/opaque relay and transaction amount/history controls. Older numbered test files retain historical Server-owned scheduling expectations and are not the current sync specification. Their retired architecture is replaced by `test_wallet_server19.py` and `test_wallet_server20.py` and `test_wallet_server21.py`.

Build 22 adds `test_wallet_server22.py` for late completed preservation, archive read-back, rejection of incomplete or mismatched evidence, idempotency and saved-profile round trips. `build22_preservation.js` checks pending-list rendering.

Build 23 adds report freshness notification lifecycle and saved-report access checks, plus `build23_access.js` for sidebar and report-button rules.

Build 24 adds system-wide saved ownership, exact identity aliases, thirty-minute history/ownership checks, automatic Bitaroo source matching before questions, and transaction-owned vault policy configuration/approval/cancellation. Set WALLABY_AGENT_SOURCE to the matching current Agent source for independent grouped-refresh receipt validation. The estimator JavaScript check is tests/build19_estimator.js and the exact constructed PSBT destination check is test_refresh_output_address.py.

Build 25 adds test_wallet_server25.py: retained-name collisions, current-name resolution, exact source aliases with different owners, original/history persistence, background checks and a full annual replay keeping the two Treasury wallets separate.

Build 26 adds test_wallet_server26.py for known cross-owner Bitaroo sources outside the active trace, single-credit event ordering, sender-fee isolation, exact receipt binding, retained balance acquisition and annual cost/proceeds. Address-panel removal is covered by build84_refresh_samples.js; ordinary address navigation/generation remains covered by build70_addresses.js.

Build 27 adds test_wallet_server27.py for real HTTP script routes, bundled dependency order in live/exported HTML, complete salary projection invariance when distributor balances change and rejection of a distributor also selected as a source. build27_builder.js renders both new and saved diagrams with the actual inline vault component.

Build 28: build28_salary_connections.js checks shared curved routing, all attachment sides, card-edge connection controls, centre editing, keyboard interaction, live dragging, editable labels, removal and Escape for both stages. build28_display.js checks compact sats boundaries/signs and browser-only preview lifetime including late replies. test_build70.py verifies deterministic read-only derivation and discovery of later receipts.

Build 29 adds build29_amounts.js: real transaction amount-editor rendering at zero/small/large values and programmatic updates, full entry notation independent of focus, calculated first-payday labels before/after fees, zero allocations and non-interactive fixed arrows. The complete Salary view regression also verifies calculated labels for every source.

Build 30 adds test_wallet_server30.py for total-cost versus per-BTC units and independent repricing for personal/SMSF holdings. build30_cost_tooltip.js checks the distinct total/average labels and exact decimal display arithmetic; build6_ui.js retains wallet-icon, unavailable-basis and signer coverage.

Build 31 adds `test_wallet_server31.Salaries` and `.RestoreControls` for after-sharing gross/net figures, automatic allocations and multipliers, blank defaults, exact-node availability and server rejection. `build31_routes.js` checks stable spatial port ordering for both sizes, `build31_processes.js` checks completed participant retention/final removal and per-node Restore reasons, and `build31_salary_view.js` checks actual Salary card labels and blur defaults. The current lifecycle model is covered by Server 19–22; the Build 90 class is used only as an invented-data fixture, not as a current sync specification.

Build 32 adds `test_wallet_server32`: live/expired/remembered nodes, syncing versus ready health, busy/ambiguous nodes, session and Host/Origin enforcement, JSON-only version failures and no-work status reads. Set `WALLABY_DESKTOP_SOURCE` to Desktop Build 1 `src` to run its actual adapter in an isolated subprocess against the Server with real OPAQUE enrollment/login, identity validation and session rotation. `desktop32_integration.py` is a test-only adapter runner and never changes Desktop source.

Build 33 adds `test_wallet_server33.AccountChooser` for the pre-login dated/undated user list, strict field allowlist, session/Host/Origin boundary, no stored-data mutation and unchanged authenticated account records. Desktop adapter integration also checks the date before login.

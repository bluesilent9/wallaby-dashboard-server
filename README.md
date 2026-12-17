# Wallaby Dashboard Server

**Version 1 Build 63 · Development · Ubuntu or Kubuntu 26.04**

Wallaby Dashboard is the headless Bitcoin Server for Wallaby Wallet Desktop. It manages wallets, vaults, transaction coordination and Australian CGT working papers. The Desktop handles the user interface, and signing retains independent local review.

[Wallaby Suite Wallet page](https://bluesilent9.github.io/wallaby-suite/wallet/) · [Wallaby Wallet Desktop](https://github.com/bluesilent9/wallaby-wallet-desktop/tree/Development)

See [installation and migration](docs/CLEAN_INSTALL.md). Install the `wallaby-dashboard-server_1.0.0~dev63_all.deb` from this branch with APT. Its Debian package ID remains `wallaby-wallet-server`, so an upgrade keeps its service, profiles, credentials, backups and protocol and can supersede earlier Development builds. Stable 1.0.0 sorts higher in APT. Selecting Development after Stable is an explicit package downgrade. Use Wallaby Wallet Desktop V1 Build 52 or later for the Dashboard version badge. Build 51 and earlier continue to use the existing protocol and may omit that badge.

This release includes completed-financial-year Bitaroo ZIP verification, review of individual statement discrepancies and optional passphrase-protected API keys in profile backups. Desktop 52 also includes the revised Authorise view.

<details>
<summary>Earlier Wallet Server development notes</summary>

# Build 59 changes

- Bitaroo evaluates recent order-book continuity using an authenticated record overlap.
- Separate status details explain discrepancies, limited coverage and balance checks.
- The annual Record Verification Check compares AUD and BTC PDFs with the saved records without replacing them.

# Build 57 changes

- Desktop 44 uses the configured Server SSH transport to read public
  Mempool information without a Wallet user sign-in.
- Bitaroo uses separate read-only credentials for the signed-in owner's
  Personal and SMSF accounts. The Server retrieves balances and available
  history from Bitaroo's public documented API without a website login.
- Order-book continuity cannot establish Express coverage. Reconcile using
  statement evidence; do not substitute an incomplete history for the
  existing ledger.

# Build 56 changes

- Enrolled Desktop installations can use public Mempool data and redacted service diagnostics while signed out.
- Authenticated Desktop log collection reports individual peer outages and expired requests.

## Build 55 changes

- Login can load saved statement inputs while the Agent Hub is writing its own state.
- Saved statement reads still wait for a statement update or profile replacement to finish.

## Build 54 changes

- The account-presence endpoint reports authenticated sign-ins independently of the device heartbeat.
- Editing or deleting a profile is blocked while that account has a signed-in Desktop or mobile session. The server checks and commits the change under the authentication registry lock. Desktop Build 41 shows these controls in the user chooser, and keeps current-account password changes separate.
- No change to Wallet Server transaction signing or existing vault formats.

<p align="center"><img src="assets/logo.svg" width="112" alt="Wallaby Wallet"></p>
<p align="center"><img src="assets/logo.svg" width="112" alt="Wallaby Wallet — Wallaby and Bitcoin"></p>
<h1 align="center">Wallaby Wallet Server</h1>
<p align="center">Your Bitcoin. Managed together.</p>

**V1 Build 57 · Development. No Stable release is available yet.**

[Explore Wallaby Wallet](https://bluesilent9.github.io/wallaby-suite/wallet/) · [Wallaby Suite](https://bluesilent9.github.io/wallaby-suite/) · [Development installer](dist/wallaby-wallet-server_1.0.0~dev57_all.deb) · [Checksums](dist/SHA256SUMS.txt) · [User guide](docs/USER_GUIDE.md)

Wallaby Wallet Server is the Bitcoin-focused successor to Wallaby Dashboard. It coordinates family wallet management, single-signature and multisignature wallets, height-locked vaults, transaction building, optical archive requests, balances, a node-backed Mempool explorer, salary planning and Australian CGT working papers. The interface is branded **Wallaby Wallet**.

Private wallet material and signing remain on independently controlled Wallaby Agents. The server's statements are proposals; Agents must independently validate and locally authorise sensitive actions. This development software is not a guarantee against loss of funds.

## Version 1 Build 53

Desktop Stage 3 checks current synchronized Core funding wallets, policies
and selected inputs without loading the account's historical tracing data.
See the [Desktop preparation contract](docs/SERVER53_PROTOCOL.md).

## Version 1 Build 52

- Delete Transaction removes the selected pending Desktop attempt and its
  reserved inputs, even while a signer is offline. Only opaque replay and
  withdrawal identifiers remain.
- See [the deletion protocol](docs/SERVER52_PROTOCOL.md) for compatible
  Desktop and protected-node updates.

## Version 1 Build 51

- Authenticated Wallet Desktop clients on this Server can share the fixed
  redacted diagnostic events automatically. No administrator file or
  target-local toggle is required for compatible clients.
- See [the Desktop diagnostics contract](docs/SERVER51_PROTOCOL.md) for
  connection and version requirements.

## Version 1 Build 50

- Signed-out protected Desktops can opt in to remote diagnostics over their
  authenticated node connection. Requesters still require the local administrator
  grant.
- Desktop review cancellation accepts a durable unattempted denial from a
  compatible protected signer. Generic denials and unresolved signing or
  broadcast routes retain their reservations.
- The [Desktop protocol changes](docs/SERVER50_PROTOCOL.md) describe the
  paired-client requirements.

## Version 1 Build 49

The authenticated Clients inventory distinguishes a signed-in Desktop from its protected Core connection on the same device. A merged card prefers the installed version reported by the signed-in Desktop.

## Version 1 Build 48

Supports administrator-authorised downloads of redacted diagnostic events from opted-in Desktops. See [the remote diagnostics protocol](docs/REMOTE_LOGS_PROTOCOL.md) for the local grant file.

## Version 1 Build 47

Adds an account-scoped, Client-encrypted vault for Bitaroo logins. Exchange access runs on Desktop. Portable profiles include the ciphertext and exclude legacy API keys.

## Version 1 Build 46

Adds account-scoped Bitaroo API credentials for manual Desktop exports. Stored keys are service-only and excluded from portable profiles.

## Version 1 Build 45

Adds authenticated connected-device inventory for the Desktop Clients page. Devices that support it prove a stable installation identity across their Desktop and protected node connections. Existing Agent and mobile protocols remain available.

## Version 1 Build 44

Headless Wallet Server with authenticated desktop, Agent and mobile APIs. Use Wallaby Wallet Desktop for the interface. Salary Builder stores one encrypted plan per account and migrates old plans on first authorized use. Build 30 supports the encrypted salary feature. See the [API contract](docs/DESKTOP_SALARY_VAULT_V1.md).

For new or reset accounts, run `enroll_wallet_account.py` **on the trusted client**, from a locally extracted copy of the Server package, through a verified SSH loopback tunnel. Use `--first-user "Name"` on a new family profile, or `--user-id <account-id>` for an existing profile that needs a password. The script prompts for a password locally and sends only OPAQUE protocol messages.

## Version 1 Build 43

Desktop one-click Send can use an ordinary authorised broadcast node without funding wallets. See the [ordinary broadcast transport contract](docs/DESKTOP_ORDINARY_BROADCAST_V1.md).

## Version 1 Build 42

Adds one-click Send for a compatible Desktop and protected node. Signing still requires local review and approval. See the [automatic Send contract](docs/DESKTOP_AUTOMATIC_SEND_V1.md).

## Version 1 Build 41

Adds an authenticated Desktop pending-workflow index and atomic cancellation for unsigned requests. See the [pending-transactions contract](docs/DESKTOP_PENDING_TRANSACTIONS_V1.md).

## Version 1 Build 40

Reopening the same payment after closing an unsigned Desktop preview can replace that preview safely. Confirmed cancellation withdraws undispatched approvals atomically. Approvals that may already have reached a node keep their reservation. The new private Desktop funding snapshot provides provisional wallet inputs for local editing previews without sending the diagram.

## Version 1 Build 39

Expired Desktop reviews release reserved inputs when no approval was delivered and no signatures or Send exist. Conflicts return typed reason codes. Existing approvals and replay protection remain in effect.

## Version 1 Build 38

Agent HTTP and Desktop transaction workflow diagnostics now report slow or interrupted responses without recording request content. Closing a connection before a reply completes no longer triggers a second reply on the same socket.

## Version 1 Build 37

Adds the isolated Desktop Build 20 Transaction Builder workflow for multiple funding wallets, verified signer progress and a separately approved Send. The drafting Desktop can use a synchronised Server-connected node. See the [v2 contract](docs/DESKTOP_TRANSACTION_WORKFLOW_V2.md).

## Version 1 Build 36

Adds the dedicated Desktop transaction preparation API for exact, provisionally reviewed payments and independently approved signer routing. See [the Desktop API contract](docs/DESKTOP_TRANSACTION_PREPARATION_V1.md) for supported wallet policies and signer requirements.

## Version 1 Build 35

Supports encrypted private Transaction Builder draft sync for Desktop Build 16. Desktop drafts have a separate revision and store from browser workspaces and encrypted templates. Clearing keeps a revision to prevent a stale editor from restoring the draft. The draft endpoint only stores ciphertext.

## Version 1 Build 34

Supports Desktop Build 15 encrypted template sync and password changes. The Server saves ciphertext by account and commits password changes with their matching vault revision in one update. Administrative password recovery preserves the encrypted vault. See [password recovery](docs/PASSWORD_AUTH.md).

## Version 1 Build 33

Includes stored dates of birth in the existing pre-login account list for Desktop Build 4’s account chooser. Uses the stored DD/MM/YYYY format and omits absent dates. No additional account fields, authentication changes or data migration. Existing browser and authenticated responses remain compatible.

No password or profile reset is required.

## Version 1 Build 32

Adds the authenticated, data-only Desktop capability endpoint. Live node connectivity is distinct from builder readiness, using normal connection expiry and cached Core health without starting RPC work on a status read. Browser APIs, OPAQUE accounts, templates, reports and independent Agent approval remain unchanged.

No password reset, profile reset or Agent update is required.

## Version 1 Build 31

Connection dots are ordered by their destinations in Transaction Builder and both Salary diagrams, avoiding unnecessary crossings. Pending wallet requests omit unrelated nodes, retain completed extinction participants until the whole operation finishes, and offer guarded per-node restoration. Salary cards show calculated gross and base net allocations, with clearer multiplier and empty-input behavior. Wallet tooltips label total acquisition cost without the AUD suffix.

No Agent update or profile reset is required.

## Version 1 Build 30

Wallet tooltips distinguish total unrealised profit/loss, total acquisition cost for the Bitcoin held, and average acquisition cost per BTC. The former “Purchase Price” label described the total retained cost, not a one-Bitcoin price. Display averages use exact decimal arithmetic; saved acquisition costs, CGT calculations and profit/loss values are unchanged.

No Agent update, profile reset or Ownership rerun is required.

## Version 1 Build 29

Restores full Bitcoin pipe notation in amount-entry controls at every balance and focus state. Small read-only amounts keep the sats-only display. Salary source-to-distributor arrows show the calculated first-payday Bitcoin amount, including fee deduction when the funding estimate is available; labels remain uneditable.

No Agent update or profile reset is required.

## Version 1 Build 28

Salary Builder uses card-edge connections and smooth, nearest-side arrows in both stages, matching Transaction Builder. Bitcoin amounts below one million sats display as sats only. Unused receiving-address previews remain browser-only and are discarded when the page session ends; confirmed receiving history remains discoverable.

No Agent update or profile reset is required.

## Version 1 Build 27

Fixes the missing inline vault component when starting a Transaction Builder diagram or opening a template. The shared estimator and inline vault component are bundled before Transaction Builder. Salary Builder funding remains based only on selected source wallets; a Distributor Wallet’s existing balance is excluded.

No Agent update or profile reset is required. See [validation](VALIDATION.md).

## Version 1 Build 26

Removes the Address Book’s “Compare disc addresses” panel. Fixes false Bitaroo source questions when another family member’s supplied wallet transaction falls outside the current owner’s cost-tracing subset. Source matching checks all supplied wallet evidence, retains saved ownership, and binds the match to the specific statement deposit. Known external receipts are credited once without consuming the sender’s parcels or charging the sender’s network fee to the recipient. Balance Trace also seeds retained deposit episodes directly. Existing questions remain for genuinely unresolved sources or destinations.

No Agent update or profile reset is required. See [validation](VALIDATION.md).

## Version 1 Build 25

Fixes CGT and background ownership checks falsely rejecting renamed wallets whose retained original names match. Calculations consistently use the current Wallet Server names, while stable wallet IDs, saved ownership, Core names and rename history stay unchanged. Old and replacement Treasury wallets are kept separate through annual replay and balance tracing. A genuine conflict between current names identifies both resources rather than reporting missing records. No Agent update or profile reset is required.

## Version 1 Build 24

CGT reuses complete blockchain history and checked ownership for 30 minutes. Older information refreshes automatically; background discovery also refreshes unchanged wallets when their complete history reaches that age. Saved system-wide assignments unlock Transaction Builder and Salary Builder without requiring another manual Ownership run. A failed CGT calculation stays on its activity screen with its specific error and diagnostic context.

CGT has no Review Items collection or report section. Tracing checks supplied wallet and exchange records first, then asks the established source/destination questions only where unresolved. An answer confirming an owned but unprovided account stops the run for its records. Confirmed external receipts receive the appropriate acquisition treatment; no fabricated zero-cost parcels or excluded-proceeds partial reports are published. Technical tracing failures stop with diagnostics rather than being labelled missing uploads.

Vault height configuration now opens inside Transaction Builder using the same calendar, timezone map, editable height and estimates as Wallet Builder. Both show a live two-unit countdown to the most likely estimated unlock time, using the vault-card format. Agent policy approval, archive handling and cancellation remain attached to the transaction; Wallet Builder is for new wallets. The exact proposed address remains visible in Address Book. An active descriptor wallet can appear twice in a diagram, with the second card representing a reserved new receiving address. Exchanges remain limited to one card.

Existing profiles and pending transactions are retained. No Agent protocol update is required. See [validation](VALIDATION.md).

## Version 1 Build 23

Ownership age no longer generates a notification or prevents CGT report creation. Automatic discovery remains cooperative idle-priority background work. Without a ready node the affected pages show “Node not connected. Data may be out of date.” Vaults and CGT Report use the same node-connection sidebar lock as transaction tools. A CGT run can refresh its required chain history without a manual Ownership run; genuinely missing assignments and invalid inputs still require correction.

Saved CGT history and financial-year totals remain available offline. A non-dismissible warning gives the last successful report timestamp in UTC after more than seven days (yellow) or thirty days (red). It is unread until CGT Event History, CGT Report, Financial Year Totals or Notifications is visited. Earlier Ownership-age notices are removed automatically. No Agent update or profile reset is required.

## Version 1 Build 22

Already-received Extinct preservation tasks clear after signed completion and actual archive verification. Existing profiles and pending builds are retained.

## Version 1 Build 21

Reserved `.wallaby-history-*` staging, `Wallaby policy …` monitor and `Wallaby key …` accounts are excluded before advisory grouping and descriptor deduplication. Retained staging copies cannot shadow or contaminate the real Extinct archive hint. Staging is also excluded from normal historical discovery and unloaded-wallet warnings. Policy/key accounts remain available in signing and Builder inventories; no wallet or retained recovery data is deleted or merged.

Use Agent Build 102 on both peers for its matching direct-discovery fix and stable Extinct receiving selection. Denial handling remains Agent-local. Existing profiles, builds, policies and outcomes are preserved; no reset is required. See [validation](VALIDATION.md).

## Version 1 Build 20

Restores informational wallet snapshots from currently connected source Agents. With Agent Build 101, Server-only observations are grey advisory rows; directly verified usable routes are green, and the receiving Agent alone applies its denial list. The Server sends hints regardless of denials, pairing or earlier transfer outcomes. Disconnecting a source withdraws its hints on the next exchange; reconnecting requires a current public inventory before hints return. Empty snapshots clear old hints. Saved profiles and wallet builds remain intact.

These are display-only `wallet_sync_offers` snapshots with `source_online=true`, not executable wallet-transfer requests. They keep Extinct as one archive, omit internal policy monitor accounts, and preserve Build 19's removal of Server transfer scheduling and scope control. Use matching Agent Build 101 for the advisory display. See [advisory contract](docs/SYNC_ADVISORY.md) and [validation](VALIDATION.md).

## Version 1 Build 19

Routine wallet discovery and re-sync are now owned by directly paired Agents. Wallet Server no longer constructs wallet offers, address subsets, source routes, transfer queues or retries. Use Agent Build 99 or later on both peers, pair them directly and review receiving locally. The Server continues rendezvous/opaque relay and explicit wallet lifecycle, Builder and transaction requests. Saved profiles, policies, in-progress builds, earlier transfer proposals and real outcomes remain intact; no reset is required.

A fresh Core wallet directory can withdraw an obsolete preserve-only request for an archive that no longer exists on that Agent. An unloaded archive is not missing. Withdrawal does not cancel the whole extinction, affect other Agents, mark preservation successful or authorise deletion. See [Agent-owned sync](docs/AGENT_OWNED_SYNC.md) and [validation](VALIDATION.md).

The sections below describe earlier releases. Build 19 supersedes their executable Server sync scheduling; Build 20 restores informational hints only.

## Version 1 Build 18

Unrelated unloaded receiver folders no longer hide public Extinct sync reviews. With current Agent 98, the receiver checks its unloaded wallets inside the locally approved receive, refuses active ownership conflicts, merges an existing archive and restores prior loaded states. The Server does not mark its partial inventory complete or claim those wallets are absent. Ordinary private-wallet discovery retains its complete-destination requirement. Earlier outcomes and local permissions remain in place; no Agent update beyond Build 98 or profile reset is required.

## Version 1 Build 17

Extinct summary discovery now includes the current Agent archive name `extinct_watch`. A freshly verified complete destination inventory can create a new receive offer after a previously completed import has been deleted locally. Earlier outcomes remain recorded; the new invitation has its own challenge and requires normal pairing, permission and local review. Failed, stale, scanning, unloaded or reconnected inventories do not prove deletion. Agent Build 98 separately improves preservation review guidance; the Server fixes also work with Build 97. No profile reset is required.

## Version 1 Build 16

Extinct synchronisation now offers the whole current archive instead of renewing an obsolete subset. Stored native history can be compared even without a local scan receipt, and a preservation request waiting for that history no longer blocks the update. Existing receiver history and LOST labels are merged by the Agents; no wallet deletion, recreation or profile reset is required. Current Agent Build 97 already supports this procedure. See [Extinct history sync](docs/EXTINCT_HISTORY_SYNC.md) and [validation](VALIDATION.md).

## Version 1 Build 2

New in this build: OPAQUE passwords with preserved existing profiles, Agent–Agent/Mobile–Agent opaque relaying, role-bound QR pairing contracts, multisig channel readiness, and BTC-only mobile balance responses. Matching Agent and Mobile changes are required before the new encrypted peer workflows can operate. See [secure relay](docs/SECURE_RELAY.md), [password migration](docs/PASSWORD_AUTH.md) and [mobile data](docs/MOBILE_DATA.md).

## Earlier rename migration

The rename reset the product version from Dashboard V1 Build 190 to Wallet Server V1 Build 1; this release advances it to Build 2. Saved profile formats, existing wallet identities, rename history, builders, vault policies and signed in-flight requests do not reset. Existing Agent communication keeps its established, product-neutral signed formats. New mobile messages use the `wallaby-wallet-mobile` protocol.

The new **Mobile Devices** page supports explicit QR pairing, per-user encrypted relay and password-authenticated account reads, automatic reconnection authentication, revocation, and current public verification claims. Mobile transport uses a separate SSH-loopback interface on **56444**. The existing Agent interface remains on **56443**, and the browser interface remains on **38951**. Mobile comparisons never approve a wallet, sign a transaction, run a Core RPC or bypass an Agent prompt.

This release implements the **server stage only**. The Android application and Agent QR screens will be implemented separately. The server can be upgraded independently; existing Agent workflows remain available. Restoring extinct managed signers retains locally recorded original role evidence. Receiving is selected and approved on current directly paired Agents; Server no longer routes restoration copies.

## Installation and upgrades

Ubuntu/Kubuntu 26.04 LTS: download the Development DEB, verify its checksum, then install with `sudo apt install ./wallaby-wallet-server_1.0.0~dev33_all.deb`.

The new package replaces `wallaby-dashboard`. Its migration stops the previous system service, moves existing application data and cache to `/var/lib/wallaby-wallet-server` and `/var/cache/wallaby-wallet-server`, preserves the data byte-for-byte, and starts `wallaby-wallet-server.service`. Existing legacy data paths remain compatibility links. Conflicting nonempty old/new profiles are never silently merged. Stop manually launched copies before upgrading. No live installation is performed by the build process.

See [installation and migration](docs/CLEAN_INSTALL.md), [mobile/Agent integration contract](docs/MOBILE_VERIFICATION.md) and [validation](VALIDATION.md).

## Repository and project boundaries

`Development` contains this build. `Stable` contains release information until a Stable version is explicitly approved. Wallaby Wallet Server replaces the former Dashboard project. The old repository is retired; its Git history is preserved locally. Mobile and Agent repositories are separate projects. This repository does not implement firewall management, email hosting or other general server-management features.

Licensed under AGPL-3.0; see [LICENSE.txt](LICENSE.txt). Bundled components retain their own notices. QR generation uses Project Nayuki's MIT-licensed library.

Build 3 adds direct-peer SSH rendezvous policy and path status, Mobile–Mobile courier support, shared ten-account admission and bounded authentication/relay work. Agent/Mobile implement direct SSH using [DIRECT_PEERS.md](docs/DIRECT_PEERS.md). Matching clients are required; the Server never receives SSH credentials or opens peer ports.

Build 4 restores the original Wallaby-and-Bitcoin logo and changes password creation to 8–1,024 characters with at least one digit and one punctuation/symbol character. Saved passwords and profile data are not reset.

Build 11 migrates older saved extinction records that predate the newer wallet metadata, so a retained old replica and its verified Extinct copy are traced as one account. Reconciliation runs before explicit Ownership tracing as well as during background discovery; frozen requests and Agent receipts are unchanged. Accepted personal and SMSF Bitaroo PDFs now persist independently of wallet-tracing success, and freshness warnings use their paired statement dates. Saved calculations are not marked complete by an upload. No Agent update or profile reset is required.


Build 12 keeps public wallet source offers visible when receiving is denied, without creating executable transfer requests. If an Agent restarts and regenerates its signed preview, an unattempted invitation is renewed with a fresh challenge and fresh local choices. Frozen reviews, active work and recorded outcomes are retained. No profile reset is required.


Build 13 adds the Agent Build 93 disc-source display contract. Signed version-3 public previews may contain `source_storage` (`node` or `disc`); the Server verifies and forwards the exact signed envelope unchanged. Public discovery offers can show a current Agent-reported storage hint before a preview exists, including denied wallets. Signed previews take precedence; stale, reconnected or conflicting inventory is not used. This is presentation metadata and does not approve receiving, relax pairing or expose archive paths. Use Agent Build 93 for the new disc icon. No profile reset is required.


Build 14 adds an administrator SSH forwarding audit and selected-key repair tool. It addresses an SSH key enrolled for a single media port being reused by an Agent: SSH login succeeds but the Agent forward is denied before reaching Wallet Server. Administrators can explicitly remove port restrictions for one trusted key, with a backup and no changes to other accounts or global sshd policy. Installation does not change SSH permissions. See [SSH access repair](docs/SSH_ACCESS.md).


Build 15 fixes first-time unpaired wallet discovery: a successfully scanned loaded source remains visible even when that Agent has unrelated unloaded folders. Freshness and connection checks apply to partial inventories; destination absence still requires its complete inventory. New Agents also share their signed permission-handshake identity with the relay identity store, without running Wallet Builder or replacing an existing Builder identity/challenge. Discovery and deny controls work before direct pairing; transfers still require pairing and local permission. No Agent update or profile reset is required.

</details>

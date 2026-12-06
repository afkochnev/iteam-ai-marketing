# Windows hotfix execution candidate: b17 → 0515, schema 0045

This is a separate local review candidate. Preparation does not install code,
change the existing adapter, refresh a release receipt, approve an owner request,
or issue runtime commands. No application/schema 0046 code belongs in its package.

## Existing contracts and reuse boundary

The accepted PR135 admission remains a read-only preflight. It requires the exact
running b17 source, the original task and public tool hashes, two stable snapshots,
local signed target images, and a fresh official approval. PASS_FOR_REVIEW is
neither installation authority nor a legacy release binding.

The installed windows_0045_rollout.py is pinned to 0042 → b17 and calls migration.
The existing autostart/binding chain also pins b17. This candidate uses a distinct
contract/controller/native/start path; it does not change module globals to make
the old installer accept 0515. Public transport/stop/fence/checkpoint patterns
remain reference implementations. The checkpoint kernel remains hash pinned.

## Fixed scope and authority

The source is b17f629fcb3d354b2c41ef137db4a434ddfec90f; the only target is
0515ac427b5ff7cdeac642d98c2a4184b8ffa5a9, profile cta-diag-0515-v2, signed build
47647878195. Schema stays 20261203_0045; there is no migration command.

A canonical UTF-8 plan (without BOM or trailing newline) binds the exact root,
source observation/task/files/private-binding fingerprints, datastore/network
anchors, all 12 services, immutable image references and actual local image IDs,
package file bytes and controller, approval run/receipt, and maintenance limits.
Registry digest and local image/config ID are separate fields.

A new Windows owner approval is a separate strict contract. Its expected byte hash
must be supplied from the owner's explicit decision. It binds the plan/package
and a fresh one-use operation. False, missing/extra, wrong-hash or expired approval
and a review-only preflight renamed as approval are rejected. The official receipt
remains separate; verification never extends its 3600-second expiry. The expired
receipt #5 is not used as current authority.

Every normal mutation requires the unchanged official verifier, exact profile/
build/image identity, valid owner approval and unchanged package bytes. Source
preflight runs before the first mutation. Stopped/passive/target phases require
their own validators; the b17-only reader is not relaxed for those phases.

## Ordered execution and containment

The controller requires: source preflight → close barrier → disable owned task →
stop all 12 → quiescence/queue/history/anchor checks → database readonly fence →
fresh encrypted checkpoint and actual isolated restore0045 → exact target staging
and passive backend/frontend runtime plus history checks → fresh approvals → stopped active-mode target
preparation → fence removal → ordered start → same-generation active readiness,
frontend metadata and heartbeats → disabled task rebind/readback → fresh enable approval → bound local bridge verification → READY.

The restore gate separately checks roles/ownership/ACL and only the proven index formatting equivalence, while all other catalog properties stay strict. The earlier preflight hash links the review history; fresh native observations remain mandatory.

The separately preserved isolated PASS proves the synthetic scenario; it does not
replace a new checkpoint, actual restore or history proof for a working cutover.
No production proof can be supplied through a fixture or arbitrary plug-in CLI.

The target startup mechanism operates only on already-created exact container IDs
and immutable config identities. It does not recreate missing containers, invoke
the old autostart chain, or select a different release. Target restart policy is
no, so Docker restart cannot bypass startup authorization. Fresh startup approval
remains mandatory; READY JSON does not extend an expired approval. This candidate
does not grant persistent unattended restart authority.

After an uncertain mutation, containment remains bounded to 600 seconds under
the previously approved emergency scope: close barrier, disable task, stop and
verify exact owned applications/children, fence the database readonly, and verify
unchanged datastore/network anchors. Containment must remain possible when normal
approval expires or GitHub becomes unavailable. Any unknown ownership/anchor or
failed action is partial/unconfirmed and requires operator review.

There is no automatic b17 rollback, database restore to working data, downgrade,
broker replay/purge, or emergency start/task-enable/fence-off operation.

## Review and validation limits

The controller has an exclusive fixed host lock and a new per-operation journal;
there is no automatic retry/resume. Error output is bounded and does not include
private environment values or native stderr.

Local tests use synthetic temporary roots, fake approvals and controlled native
responses. They are never owner approval or production admission. The current
adapter, working data, task, WordPress and GitHub remain outside preparation.
Before installation, the final package/native mechanism must pass review, obtain
fresh genuine official and Windows owner approvals, and satisfy every live gate.

## Local access and review boundary

The existing local bridge checks the b17 profile periodically. It cannot safely
remain attached to a 0515 cutover. The reviewed source bridge is therefore bound
separately by PID, Windows creation ticks, executable, script and profile hashes;
a changed process requires a new review, not automatic recapture.

The new localhost bridge belongs to this separate mechanism. It must bind both
ports 3000 and 8000, check exact target IDs/configuration/generation, and stop only
children it owns. The frontend image does not supply a Python transport. A saved
bridge state or a caller-provided runtime JSON/hash alone grants no start authority.
The registered owned task and fresh signed/owner approvals must bind startup.

All persistent review/runtime artifacts carry hashes and public identities.
Private service environment values travel in memory through named process
environment variables; they are not embedded in command lines or Compose JSON.
Container configuration and exec-form health checks must be preserved; an
unsupported property is a blocker before source removal, never silently dropped.

The review package must record the exact local diff and focused test results.
A green controller fixture does not establish a native production PASS. In
particular, simulated approval/signature responses cannot replace a genuine fresh
receipt, current source admission, checkpoint/restore or a real cutover decision.
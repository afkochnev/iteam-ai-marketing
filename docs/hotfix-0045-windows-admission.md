# Exact 0045 Windows admission preflight: b17 → 0515

This is a separate, reviewable admission preflight. It has no installation,
activation, recovery, task-write, container-lifecycle or database-write command.
The installed exact-b17 adapter and its guards remain unchanged. The output is
`PASS_FOR_REVIEW`, with installation/activation authority explicitly false. It
is not an input accepted by the old installer and must not be renamed into one.

## Fixed scope and release trust

- Source: b17f629fcb3d354b2c41ef137db4a434ddfec90f.
- Target: 0515ac427b5ff7cdeac642d98c2a4184b8ffa5a9; schema 20261203_0045 unchanged.
- Profile: cta-diag-0515-v2; signed build run 47647878195 (Release images #67).
- Both immutable image references are pinned in the module; no tags or arbitrary
  application SHA, schema, profile, build or local JSON claiming PASS are inputs.
- The unchanged official `verify_approved` from 89640ed is called directly.
  Four verifier/profile/binding/ops Git blobs are SHA256-pinned, with only CRLF/LF
  checkout normalization. Source, accepted merge CI attempt 1/all five checks,
  signatures/provenance/SBOM, production owner approval, receipt/artifact hashes,
  branch/environment policy and the 3600-second expiry remain mandatory.
- The same official owner/freshness/policy gates run again after observation.
  An expired or unavailable proof is denied. No receipt is renewed or rewritten.

## Windows compatibility and source proof

The new reader uses only the local Windows `desktop-linux` npipe context and
bounded reads. It neither pulls images nor invokes old NativeBackend.preflight
(which writes backups and ACLs). Images must already exist locally.

It checks public accepted b17 tool/config fingerprints before native reads;
then obtains two independent snapshots. Both must match the separately reviewable,
hash-pinned source inventory in infra/release/hotfix-0045-windows-source-baseline.json.
The baseline was captured with two equal read-only Docker metadata reads and known
source-file pins, without lifecycle commands, SQL or a live admission attempt.
A replacement made before the first admission observation is therefore rejected.
Any changed container ID/StartedAt or datastore/network anchor needs a new reviewed
baseline; it is never refreshed automatically. It binds the actual registry RepoDigest,
local image/config ID, Linux/AMD64 platform, OCI revision/source and backend
BUILD_SHA. A local image ID is not treated as a registry digest.

All 12 b17 applications must be owned and running, with stable IDs, start times,
images, mounts, networks and restart policies. PostgreSQL/Redis and the internal
core network must remain unchanged, with no unknown core-network members.
Source readiness must be active b17, schema 0045, master automation off, and the
owned task Ready with the exact frozen current export hash. Business counters,
hash-bound historical exceptions, complete bounded queue discovery, empty active
queues, unchanged historical fingerprints and fresh source heartbeats are checked.
No message body, connection URL, password, provider key, raw SQL row, native stderr
or task XML is written to the public result. Source task export was fingerprinted
read-only during package preparation; this is a review pin, not owner approval.

## Frontend identity

The signed 0515 frontend runner does not declare BUILD_SHA or NEXT_PUBLIC_BUILD_SHA
in its image ENV. The preflight explicitly records that target frontend runtime
metadata has not been observed. It does not infer those fields from a JSON claim.
Authenticity is instead bound to the signed image, provenance, immutable digest
and actual local image ID. Before a separately authorized passive start, the
reviewed installation plan must supply both metadata variables with exact 0515
and verify the actual passive runtime; this remains a required gate. No
application or installed compose file is changed by this package.

## Recovery and later installation boundary

The source b17 images remain required local recovery assets. Their presence does
not authorize automatic rollback, downgrade, database restore, broker replay or
message purge. Failure is fail-closed. The policy remains
`CONTAIN_APPLICATIONS_FAIL_FORWARD_NEW_RECOVERY_APPROVAL`; after uncertain or
committed CTA effects, returning to b17 is not an implicit recovery operation.

A later installer needs a new exact Windows owner approval bound to the reviewed
mechanism/package and fresh source evidence. All 12 writers must be stopped,
barrier closed, owned task disabled and PostgreSQL fenced; datastore/network
anchors preserved. A fresh checkpoint and actual isolated restore for schema
0045, passive 0515 runtime/history verification, and still-current official
approval are required before activation. The old 0042 restore proof cannot stand
in for this gate. No old guard is removed and no such operations are implemented
or authorized by a preflight result.

## Review-only invocation after approval

Run in the reviewed checkout with normal owner GitHub authorization, an explicit
Cosign executable and Python UTF-8 mode. Root is the existing iTeam directory;
output must be a new separate review directory, outside windows/private/tools.
There is no fixture or verified-JSON option in the production CLI.

    python -B scripts/hotfix_0045_windows_admission.py --approval-run <fresh run ID> --root <absolute iTeam root> --output <new review directory> --cosign <cosign.exe>

`PYTHONUTF8=1` is needed for Windows tool output. No live invocation of this new
preflight is part of preparation. Compatibility tests use isolated temporary roots,
controlled native/API responses and failure cases; they cannot issue installation
or production approval. A historical PASS receipt does not extend its validity.
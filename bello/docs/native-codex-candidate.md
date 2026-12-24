# Managed Codex runtime and qualification

The candidate [`native-codex-0.177.4.patch`](../dev/scripts/native-codex-0.177.4.patch)
targets upstream commit `50c90d2e9294930c2a5ee77eb106498f1e2a096e`
(`rust-v0.177.4`). It carries every capability of the 0.161.0 patch:

- native output selection (direct commands, polling and Code Mode);
- Smart Execution (native async tools);
- No Need For Context (`bello_context_compaction`, `bello_context_retain_tokens`,
  `bello_context_retain_percent`);
- the Windows sandbox setup transaction and request correlation;
- lossless Windows drive-root permission paths;
- selector secret isolation.

The managed selection and Smart Execution pins still select the published
0.161.0 helper `native-codex-0.161.0-nnc-tokens-20261105` for Linux x64, Windows
x64 and macOS Apple Silicon. Its patch
[`native-codex-0.161.0.patch`](../dev/scripts/native-codex-0.161.0.patch), commit
`979011409de0a60b52f179721948e65531d26144` and
[qualified release ledger](../dev/scripts/native-codex-0.161.0-qualified-release.json)
are kept unchanged as the published helper's provenance.

Use a fresh, isolated checkout of the exact official 0.177.4 Git commit
(`50c90d2e…`), with no account credentials. The source preparation helper is
stdlib-only and makes no network requests:

```sh
python /absolute/path/to/Bello/dev/scripts/prepare_native_codex_candidate.py identity
python /absolute/path/to/Bello/dev/scripts/prepare_native_codex_candidate.py prepare \
  --source /absolute/path/to/fresh-codex-0.177.4-checkout
```

Preparation refuses another Git revision, a dirty checkout, or linked/missing
patch inputs. A local Git commit made from an extracted source archive is **not**
the official upstream commit and is intentionally refused; archive-based
experiments need their own source/archive provenance receipt. Preparation applies
the named versioned patch and updates only source-less `0.0.0` workspace versions
in `Cargo.lock` to `0.177.4`. Registry and Git dependency versions remain locked.

The JSON output hashes the candidate patch and preparation helpers. This is a
**source-input identity**, not a binary capability manifest or proof of a
successful build. Use Rust 1.99.1, upstream V8 release `rusty-v8-v152.2.0`, and
`--locked`.
`prepare_native_codex_candidate.py verify-v8 --target <target> --directory <dir>`
checks the platform's V8 archive and binding against the pins. The pins equal
upstream's `third_party/v8/rusty_v8_152_2_0.sha256`, and the release's
per-target `.sha256` manifests list the same values. The 0.177.4 `codex` binary
reports `codex-cli 0.177.4`. Keep the compiled `codex` and `codex-code-mode-host`
together; Linux additionally needs its digest-bound bundled `bwrap`, while Windows
needs both sandbox helper executables. Retain upstream licenses and notices.

Before selecting a candidate with the explicit host binary override, validate
its capabilities and exact executable hash, and run the selection, asynchronous
execution, cancellation, history, and context proofs against that **same** binary.
Native proofs use a synthetic local provider; they are not live model quality tests.
macOS results do not qualify Windows ACLs or Linux sandboxing. Do not feed a
0.177.4 candidate into the older 0.155.1 packaging/receipt helpers or overwrite
the working global Codex/Bello installation. New published URLs or download pins
must only be added after real platform artifacts and their proofs exist.

## Port notes (0.161.0 → 0.177.4)

- Upstream moved the permission tests to
  `codex-rs/protocol/src/permissions_tests.rs`. The
  `bello_permission_path_roundtrip_*` regressions moved with them.
- The No Need For Context checkpoint, cold-resume validation and summary
  accounting now live in `codex-rs/core/src/session/bello_checkpoint.rs`.
  Summary usage uses upstream's spending-only accounting: it is billed, never
  the live context measurement.
- A dedicated lock orders in-flight history writes and a checkpoint. Recorders
  hold it shared from their in-memory append until their rollout write returns;
  the checkpoint takes it exclusively before the settings lock. (0.161 held the
  session state lock across persistence. That would deadlock on 0.177.4, whose
  recorders re-enter the state lock while persisting.)
- A summary never retires incremental tool declarations (`additional_tools`
  history items, on by default for Responses Lite models), and the summary
  request does not declare tools.
- Upstream's background (async) compaction is disabled while No Need For Context
  is on. Upstream checkpoint installs drop Bello's journal marker.
- Upstream 0.177 changed steering. A `turn/steer` that arrives while a model
  response is still streaming preempts that response, whose tool calls never
  run, and the model is asked again with the steer. The context proof's
  scripted provider now re-emits such an abandoned round instead of counting it.
- Known limitation: with both realtime voice and No Need For Context on, a
  checkpoint can in theory wait on a realtime transcript write that waits on a
  thread-settings change. Bello never enables realtime voice.

On an Apple Silicon Mac (macOS 27.2.1), the build used the helper-prepared
source of `50c90d2e…` plus `native-codex-0.177.4.patch`, with Rust 1.99.1 and
the pinned V8 152.2.0 archive.

- `snapshot-build` and `verify-build` passed: codesign strict verification,
  Mach-O checks, prepared-source equality, and the V8 and toolchain pins.
- `codex --version` is `codex-cli 0.177.4`, and `codex features list` lists the
  four Bello features.
- The synthetic-provider proofs passed against that binary: selection 9/9,
  async 15/15, persistent history, context 8/8.
- Bello's own proof functions and validators were used, with one local
  deviation: child processes kept the real `HOME` (only `CODEX_HOME`, XDG and
  TMPDIR were private), because this machine forbids starting programs with a
  substituted `HOME`.
- The guarded qualification wrapper, `install-local` and the ModernBERT cases
  were left to CI.
- Rust (release, `--locked`): `codex-utils-path-uri` 86/86;
  `codex-protocol bello_permission_path_roundtrip` 3/3 (the fourth is
  Windows-only); `codex-protocol shell_environment` 4/4; `codex-features` 51/51;
  the `codex-core` filter
  (`bello native_async native_selection native_steer_generation`) 86/86.
- Windows-only code was cross type-checked for `x86_64-pc-windows-msvc`,
  without linking. That found and fixed three `windows-sys` 0.61 handle-type
  errors. It was not run on Windows.

The local macOS build embeds the patch of commit `b93f402`. Commit `f4c5ab2`
later changed only one `cfg(test)` Rust test, so the binary is the same, but the
build receipt's recipe identity no longer equals the branch's patch file.
`verify-build` or `install-local` on that local build therefore refuses it. CI
builds from the branch and is not affected.

## Candidate-only build and qualification

The separate `native-codex-candidate.yml` workflow is limited to
`ci/0.8.1-rc`. The candidate workflows (`native-codex-candidate.yml`,
`native-codex-macos-candidate.yml`) build the 0.177.4 recipe, with artifact and
cache names `…-0177-…`. The build helper preserves a strict
`native-build-receipt.json` with the exact target, source/toolchain recipe,
normalized lockfile, licenses and every executable hash. Its `proof_status`
remains `not-run`: reusable compiled binaries are not a passing qualification.

The candidate also repairs native conversion of an already-absolute Windows
drive-root URI such as `file:///D:` after lexical parent/config resolution. It
restores only the missing root separator during conversion; native-convention
and encoded-separator rejection still run first, and no filesystem permission
grant changes. The stored hostless drive-root URI also uses one canonical form
across config resolution and native-path reimport. This preserves the strict
lossless permission-path serialization check instead of bypassing it; URI
equality, hashing and sandbox permission grants remain unchanged.
Both native builds run the `codex-utils-path-uri` library tests and the
`codex-protocol` `bello_permission_path_roundtrip` regressions before saving a
build. Windows-specific root/config/parent and permission-profile roundtrips
therefore run on Windows, not merely as portable source-contract tests. A local
portable pass is not a native Windows runtime qualification.

Cargo intermediate caches may reuse an older recipe on the same target, with
`cargo --locked` rebuilding affected inputs. Ready-candidate caches never use
that fallback: their exact source/build key and complete receipt must match.

On the matching native Linux or Windows x64 host, qualify that explicit directory:

```sh
python dev/scripts/verify_native_codex_candidate.py --candidate native-candidate \
  --target linux-x64 --output-dir candidate-proof --modernbert
```

Use `--target windows-x64` on Windows. The supplied executable must report exactly
`codex-cli 0.177.4`. The wrapper does not use the published native installer or
change download pins. It checks the full build receipt before and after each
proof, binds proof-script hashes, and requires nine selection cases, fifteen
async cases (including three cold concurrency attempts and per-batch completion
batching), persistent history, all eight context-compaction cases, the bundled
Linux sandbox where applicable, and six CPU ModernBERT cases (four inference runs
and two protected-input bypass controls).
ModernBERT uses the public pinned bundle with authentication disabled; only that
download may contact an external model repository. Provider proofs use synthetic
loopback requests, empty homes, no account credentials, and rejecting proxies.

The public command runs the proof worker inside the production process guardian.
Final success additionally requires one successful worker, confirmed full-tree
cleanup and no Stop/retry. Thus native Windows sandbox helpers are exercised
inside the outer nonbreakaway Job, not only as unguarded processes.

`candidate-proof/qualification.json` is the aggregate gate. Bounded supporting
reports live under `candidate-proof/worker/`; a passing worker report alone is
not sufficient. Do not upload the guardian control directory or model/home
caches. Local mocked wrapper tests prove validation behavior, not native-platform
execution, learned-model performance, or release readiness.

## Context compaction capability (No Need For Context)

The patch also adds the opt-in `bello_context_compaction` feature, off by default.
When Bello's native backend enables it, the middle of the conversation is replaced
by a **plain-text** summary: one request without tools that asks for at most about
16,000 characters, with a single 500-second wall-clock deadline covering the attempt
and its one retry. A summary over 48,000 characters is rejected, never truncated.
Empty, refused, unfinished, tool-calling, over-long and non-reducing summaries are
rejected and the original history stays in place. The configured threshold is
checked against the model's usable context minus the summary output reserve and a
safety margin; an incompatible threshold fails explicitly and is never lowered.
The checkpoint is committed together with its companion records, an unresolved
storage commit blocks further inference until a cold resume, and a history whose
own estimate is far below the threshold is not summarized again just because the
restored usage figure predates the checkpoint. No sandbox, readable-root, network or
approval setting depends on this feature.

The pinned `native-codex-0.161.0-nnc-tokens-20261105` helper, built from source
`5b2f0182727f9d7dc89cf1c92ea5b76e4a434e0c`, includes this capability.
Its archives passed platform qualification
([Linux and Windows Server 2022/2025](https://github.com/Makson179/Bello/actions/runs/41964625798),
[macOS](https://github.com/Makson179/Bello/actions/runs/41964625824)) and the
local-archive installed-cache suites described below, including all eight
context-compaction cases (seven for the absolute tail, one for the legacy percentage
tail). The
[qualified release ledger](../dev/scripts/native-codex-0.161.0-qualified-release.json)
binds the exact archives and their qualification provenance. Bello still checks for
`bello_context_compaction` before any thread or turn and fails closed with a clear
message if it is absent; it does not fall back to another engine or change the global
Codex. The patch itself can be checked without a Rust toolchain:

```sh
python dev/scripts/verify_native_codex_patch_structure.py
python dev/scripts/prepare_native_codex_candidate.py identity
```

The first command validates every hunk count, file header and offset of the hand-edited
patch; it cannot prove that context lines match upstream, which `prepare` does with
`git apply`. Against a built candidate, `dev/scripts/verify_native_codex_context.py --codex
<binary> --output-dir <fresh-directory>` replays a synthetic loopback proof: compaction on
and off, empty, truncated, refused, over-maximum and legacy-envelope summaries, and a
pending Smart Execution call that survives a summary. It reports hashes and counts only.
All eight cases are mandatory in the Linux, Windows and macOS candidate qualification
and installed-cache suites. The validator requires every case's fifteen checks, its
cold-resume result, and its individual `context/<case>/receipt.json` to agree with the
aggregate report. Qualification binds those receipts and the proof scripts by SHA256
to the unchanged executable; the release provenance includes the exact context report
and case-receipt hash inventory. A standalone capability advertisement is not proof.

## Release archive and installed-cache gates

The current prepublication flow stays within `native-codex-candidate.yml` for
Linux and Windows and `native-codex-macos-candidate.yml` for macOS. Each proof job
qualifies its same-run build artifact, packages that exact candidate, and
cold-installs the resulting archive. The retained receipts bind the source commit,
workflow run and attempt, executable, qualification, archive and installed proof.
These workflows do not publish assets or change download pins.
The helper's proof and packaging inputs include `supervisor/appserver.py`,
`supervisor/process_fence.py`, `supervisor/state.py`,
`supervisor/filesystem_safety.py`, the distiller modules and the native scripts and
patch. Changing any of them after the helper build commit invalidates the qualified
artifacts.
`native-codex-release-qualification.yml` is retained only for manual historical
artifact replay, not this current release path. The versioned release packager
verifies the complete build, aggregate guardian receipt, worker receipt,
proof-source hashes and individual case results before creating the installer's
strict file inventory. It does not modify the compiled executable bytes or reuse
the older packaging helpers under a different version constant.

`native-codex-macos-candidate.yml` builds the same pinned upstream and patch on an
actual Apple Silicon runner. Its separate build and qualification receipts do not
replace the Linux or Windows evidence. macOS proves normal process-group cleanup;
it does **not** prove cleanup of arbitrary detached descendants. Automatic crash
continuation on macOS therefore remains fail-closed.

All release targets must then cold-install their archive through Bello's real
private-cache installer and repeat selection, async/cancellation, persistent
history, all eight context-compaction cases, and six CPU ModernBERT cases (four
inference runs and two protected-input bypass controls), plus the bundled sandbox
on Linux. Local archive transfer is substituted only during this prepublication gate; no mock
native executable or provider credential is used. A separate postpublication
gate must download the pinned archive through the normal HTTPS downloader and
verify unchanged cache reuse. That manual gate expects the full fifteen-case async
proof, including completion batching, and all eight context-compaction cases, which
the earlier `smart-execution-v1` archives do not qualify for;
run it against the currently pinned release. Passing source or candidate tests
alone does not mean these archive and HTTPS gates have passed.

Archive checksums must exist before setting public download pins. Native helper
assets are published separately from the Bello package release. The managed
helper is selected for native Smart Execution, log distillation or No Need For
Context; ordinary Codex
execution without those features continues to use the user's host Codex. No global
Codex installation is replaced by this release path.

Publishing the 0.177.4 helper takes these steps, all manual and all separately
authorized:

1. Take green `native-codex-candidate.yml` (Linux and both Windows legs) and
   `native-codex-macos-candidate.yml` runs on the same commit. Download their
   `native-codex-release-0177-…` artifacts (archive, `checksums.json`,
   `selection-manifest.json`, `BUILD-INFO`).
2. Create a GitHub-only release `native-codex-0.177.4-<label>` and upload the
   three `bello-native-codex-0.177.4-<rust-target>.tar.gz` archives.
3. Make one pin-promotion commit:
   - set `BUNDLES` and `ASYNC_BUNDLES` in
     `supervisor/runtime/native_codex_install.py` from each `checksums.json`;
   - set `PUBLISHED_VERSION = "0.177.4"` in
     `dev/scripts/release_native_codex_candidate.py`;
   - replace every `PLACEHOLDER` in
     `dev/scripts/native-codex-0.177.4-qualified-release.json`;
   - update `dev/tests/test_native_codex_install.py` and
     `dev/tests/test_native_codex_release_placeholders.py`.
4. Dispatch `native-codex-release-download.yml` with
   `helper_release_ledger=dev/scripts/native-codex-0.177.4-qualified-release.json`.
   Its runtime-root and artifact names still say `0161`. Rename them in the
   promotion commit if wanted; its tests pin those names.

After separately authorized helper publication and the exact installer pin update,
manually dispatch `native-codex-release-download.yml` on the candidate branch for
production-HTTPS qualification on Linux, macOS Apple Silicon and both
Windows/Python variants. It has no push trigger; a pin-promotion commit does not
start it automatically. Published URLs and
pins are not evidence that this gate passed: release approval requires successful
receipts on the exact final source. Both Windows variants must select the same
archive and manifest hashes. No stable Bello release or HTTPS success is claimed
by this documentation update alone.

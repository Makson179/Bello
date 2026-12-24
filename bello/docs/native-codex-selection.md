# Native Codex log selection

Subscription Codex runs through its native app-server. Disabling log distillation
uses the normal native tool results. Enabling it requires a patched Codex executable:
stock app-server notifications cannot replace results in the model's conversation.
The other provider engines do not need this patch.

Bello does not replace the user's global `codex`, modify its configuration, or fall
back to Pi when selection is unavailable. The model bundle and native executable
are separate downloads. On platforms listed in
[`native_codex_install.py`](../supervisor/runtime/native_codex_install.py), an
approved native-Codex run with log distiller enabled prepares both automatically.
Installing `Bello[log-distiller]` installs the inference dependencies; the native
helper is fetched when that execution engine is first needed, not by pip.

## Automatic preparation

The native archive and its capability manifest are pinned by SHA-256. The helper,
code-mode host and license files are cached under `~/.bello/runtime/native-codex/`
(or the host's `BELLO_RUNTIME_DIR`). A complete verified cache works offline. Each
version has its own private directory; changed or unsafe cached files cause an
error rather than replacement underneath a running process.

On Windows, native sandbox setup can grant its sandbox users read/execute access
to the public `codex.exe` launcher. Cache validation accepts these non-mutating
grants only on that checksum-verified file. Cache directories, manifests and
other bundled files still require private ACLs; write/delete grants are rejected.

The first download finishes before app-server starts, outside model-RPC timeouts.
Codex runs without the distiller, Smart Execution or No Need For Context use the ordinary
executable; Smart Execution, on by default for new configurations, uses the
published async-capable helper. Claude/Pi-only runs do not download this helper. Unsupported platforms require an explicit compatible
build; Bello does not silently turn distillation off or change the provider.

## Select an installed build

To override the pinned download with a custom build, set these host environment
variables before starting Bello:

```sh
export BELLO_CODEX_BINARY=/opt/bello-native/bin/codex
export BELLO_CODEX_SELECTION_MANIFEST=/opt/bello-native/selection-manifest.json
```

The first variable selects the executable for subscription Codex. The second is
optional for a binary whose exact SHA-256 is pinned in Bello; it supplies a
capability declaration for a separately built executable. It is not a project
configuration setting or an instruction the coder can change.

The manifest must be a local JSON object, at most 64 KiB:

```json
{
  "binary_sha256": "<actual SHA-256 of the installed codex executable>",
  "version": "0.153.4",
  "protocol": 1,
  "feature": "bello_native_selection",
  "transport_timeout_seconds": 315
}
```

Bello checks the executable hash, protocol, feature, transport deadline, and the
actual `codex features list` output before enabling selection. A manifest is an
operator's explicit declaration, not a signature or proof of correctness; only
point it at a build whose source and tests you have verified. Stock Codex, a stale
manifest, and the older 135-second build fail with an actionable error before a
distilled coder turn starts. D-off does not read this manifest or run these checks.

The current managed helper is the published
`native-codex-0.161.0-nnc-tokens-20261105` release. Its exact download pins, payload
hashes and qualification provenance are in the
[qualified release ledger](../dev/scripts/native-codex-0.161.0-qualified-release.json);
see the [0.177.4 build and qualification guide](native-codex-candidate.md) for the
current candidate recipe and the separate postpublication delivery checks.

The following hashes and proof links describe historical 0.153.4 selection-only
archives, not the current automatic-download pins. The historical Linux x86-64
Codex 0.153.4 executable has SHA-256
`852bc3d5ead7d624b7a248e9e5b738d3cd1e2ebbcbd050a1a21b115a3767c2b4`.
The bridge uses Unix sockets on Unix platforms. Automatic native selection is
available for Linux x86-64 (glibc 2.35+), macOS Apple Silicon (arm64), and Windows x86-64; the archives contain
the required native executables and license notices. The macOS executable has SHA-256
`e01aceea077958b9d9bc3645f3dbd6ab8d86f4b45e6e0a5391a20f67175a5656`.
The Linux archive includes its checksum-bound `bwrap` helper and passed
[all nine provider cases and sandbox checks before and after installation](https://github.com/Makson179/Bello/actions/runs/35449781746).
The Windows implementation uses an authenticated loopback transport instead of Unix sockets;
its manifest must additionally declare `"transports": ["tcp-hmac-v1"]`.
The Windows executable has SHA-256
`f6ccb090b699ae1bdb3f657cbc6b1967917373184cea7f2a9e1a8442d969ad8c`.
Its [Windows provider-boundary proof](https://github.com/Makson179/Bello/actions/runs/35423667824)
passed all nine cases before and after installation, plus post-run cache reuse.
This is not a universal prebuilt package: Linux ARM64/musl, Windows ARM64, and macOS Intel are not
included in the automatic-download table.

### Historical Windows build and verification

The `Native Codex Windows proof` workflow has separate build and proof jobs on
Windows Server 2025. The reusable build workflow saves a **CI-only, unverified
candidate** before any proof runs. Its exact cache key covers the upstream build
recipe, source preparation and native patch, not Python runtime code or tests.
On a matching ready-binary cache hit, source checkout, Rust setup and compilation
are skipped. Missing/evicted caches or changed native inputs require a build.
Every restored candidate's input identity and file hashes are checked before use.

The proof job downloads that run's candidate, runs the installer and bridge
regressions, checks all nine offline provider-boundary cases, then installs the
packaged bundle and repeats those cases. A failed proof can be rerun using
GitHub's **Re-run failed jobs** without repeating the successful build job.
Only successful proofs produce the verified bundle; a cached candidate is not a
supported release. Neither workflow publishes a release or modifies the user's
global Codex. The Windows archive includes `codex.exe`, `codex-code-mode-host.exe`,
`codex-command-runner.exe`, and `codex-windows-sandbox-setup.exe` together.

Windows proofs use Codex's elevated, dedicated-user sandbox. They check that
commands can write inside the workspace, cannot write to the outside fixture,
and cannot read an owner-private outside file. A separate outside file retains
its inherited ACLs, and the report records whether it remains readable. Native
Windows read grants are ACL-based: files already readable by ordinary Windows
users may remain readable even outside the configured roots. These checks do
not establish a universal read allowlist. No host permissions are broadened to
make the proof pass; only a new synthetic private fixture receives a private ACL.
See the [native Windows sandbox documentation](https://learn.chatgpt.com/docs/windows/windows-sandbox)
for host ACL requirements and the warning about Everyone-writable directories.

For a verified Windows artifact, the explicit-build configuration is:

```powershell
$env:BELLO_CODEX_BINARY = 'C:\bello-native\bin\codex.exe'
$env:BELLO_CODEX_SELECTION_MANIFEST = 'C:\bello-native\selection-manifest.json'
```

The bridge listens only on `127.0.0.1` and uses a new 256-bit secret for each run.
Both sides authenticate using fresh challenges before command output is sent.
The secret is passed only to the trusted native app-server, never stored in a
log/configuration file, and removed from tool subprocess environments even when
a shell policy requests full environment inheritance. A failed handshake retains
the original native output; it never counts as successful compression.

## Historical 0.155.1 build recipe

The source patch is [native-codex-selection.patch](../dev/scripts/native-codex-selection.patch).
It targets official `rust-v0.155.1`, revision
`be2951ea34f0d295ed0becf97079f92fa5f6950e`, not an arbitrary current checkout.
It includes the optional command/poll focus field and local selection hook,
Smart Execution scheduling (enabled per run by Bello), and related tests. Native permissions,
policy hooks, model routing and existing output metadata are preserved; neither
feature disables sandboxing. These source-build instructions preserve the historical
0.155.1 candidate, not the current managed helper or the older selection-only downloads
listed above. For the current candidate recipe (0.177.4) and the published 0.161.0
helper, see the [native Codex guide](native-codex-candidate.md).

Use a separate build directory, with no user account credentials mounted. Install
the upstream Rust/Cargo build prerequisites first. The validated build used
Rust 1.95.0 and Linux x86-64 with glibc 2.35, Clang, lld, libclang, libcap,
OpenSSL development headers, `just`, and `cargo-nextest`.

```sh
git clone --branch rust-v0.155.1 --depth 1 https://github.com/openai/codex.git codex-bello-selection
python /absolute/path/to/Bello/dev/scripts/prepare_native_codex_linux.py prepare \
  --source codex-bello-selection \
  --patch /absolute/path/to/Bello/dev/scripts/native-codex-selection.patch
cd codex-bello-selection/codex-rs
```

The preparation helper requires the exact clean source revision, applies the
patch, and aligns only source-less `Cargo.lock` workspace packages from `0.0.0`
to `0.155.1`. It does not resolve or update registry/git dependencies. Inspect
the resulting diff and use `--locked` for subsequent builds and tests.

V8 is also needed by Codex code mode. The pinned preparation helpers and build
workflows use `rusty-v8-v150.4.0`. To avoid compiling it, obtain that release's
`ptrcomp_sandbox_release_x86_64-unknown-linux-gnu` archive and Rust binding,
verify them against the release's corresponding `.sha256` file, and set
`RUSTY_V8_ARCHIVE` and `RUSTY_V8_SRC_BINDING_PATH` to those local files.

Build the native sandbox helper before Codex so the helper's exact digest is
compiled into Codex:

```sh
export CARGO_BUILD_JOBS=2
export CARGO_PROFILE_RELEASE_DEBUG=0
export CARGO_PROFILE_RELEASE_LTO=false
export CARGO_PROFILE_RELEASE_CODEGEN_UNITS=16
cargo build --locked --release --target x86_64-unknown-linux-gnu --bin bwrap
strip --strip-debug --strip-unneeded target/x86_64-unknown-linux-gnu/release/bwrap
export CODEX_BWRAP_SHA256="$(sha256sum target/x86_64-unknown-linux-gnu/release/bwrap | cut -d ' ' -f 1)"
cargo build --locked --release --target x86_64-unknown-linux-gnu --bin codex --bin codex-code-mode-host
just test --locked --release --target x86_64-unknown-linux-gnu -p codex-core --lib native_selection
```

Keep `codex`, `codex-code-mode-host`, and the exact hashed `bwrap` together in a
dedicated `bin` directory. Keep the upstream license/notices in that installation.
Check all binaries' dynamic-library dependencies on the destination, run
`codex --version` and `codex features list`, and create the manifest using the
final installed executable's hash. A fresh build need not be byte-identical to
Bello's pinned artifact, which is why the explicit manifest option exists.

## Delivery and verification

Only coder threads with distillation enabled receive the short focus instruction
and native feature flag, including resumed/revision coder work. Other roles do
not. The private channel returns only the selected text: whole original lines,
with one `[bello: log distiller cut N lines here]` line for each block left out;
no recovery handle or other metadata is appended. A command that prints a file
the run has already printed passes unchanged. The 300-second selector deadline
fits inside the 315-second native transport deadline. Missing focus, worker
failure, or a non-shorter result retains the normal native output.

The patch's Rust tests cover native direct output, code-mode output, polling's
original command, missing/malformed replies, thread-specific focus schemas and
a response after 301 virtual seconds. The validated 0.153.4 build additionally
passed a synthetic local-provider check that inspected the next model request:
D-off delivered the original text and D-on delivered the exact selector text for
both direct commands and code-mode polling, with exit code preserved. Rebuilds
should repeat that boundary check before being used for comparisons; a feature
listing alone is not evidence of model-visible delivery.

For macOS arm64, `dev/scripts/verify_native_codex_selection.py` exercises nine
offline provider-boundary cases: direct command, code-mode and polling with
selection on/off, missing focus, a custom task file, and CLI help. It uses
synthetic logs and a local provider, with no account credentials or paid model
calls. All nine cases passed for the historical macOS executable recorded above. The helper's
transport checks are separate from the learned selector's quality evaluation.

The [official app-server protocol](https://learn.chatgpt.com/docs/app-server#protocol)
remains the external native transport. The private selection channel is a Bello
extension, not an official OpenAI protocol capability.

## Explicit Windows read-root permission

Native Codex's Windows sandbox requires read access to the workspace's drive or
share root. In Bello's configuration editor, **Windows native root read** is an
explicit opt-in, off by default (`windows_native_root_read: false`). Enable it
before starting a Windows native run only when broad disk reads are acceptable.

Writes remain scoped to the assigned workspace; repository-control directories
remain readonly. Existing private Bello controller/runtime directories and the
source and isolated Codex homes are denied. Writable tool scratch stays inside
the assigned workspace. This does not enable full-access mode, relax network
policy, or change other platforms or engines. Saved threads cannot be resumed
with a different setting; start a fresh run when changing it.

## License

OpenAI Codex is Apache-2.0 licensed. The patch includes the license text and
upstream attribution; retain the upstream `LICENSE` and `NOTICE` when distributing
patched builds, and mark them as modified. The native binaries' dependencies
also retain their respective licenses. Bello's own code license is unchanged.

# Experimental Fleasion-managed Rosemary on macOS

This design uses an **unmodified upstream Rosemary source revision**, built and
ad-hoc-signed in Fleasion CI. The only deliberate difference from an ordinary
upstream executable is the **macOS code signature entitlement**
`com.apple.security.get-task-allow = true`, which enables Fleasion to read the
memory of its separately launched Rosemary process. This managed-launch
transport does not patch Roblox's executable, install proxy certificates, or
inject code into the game. Fleasion's **separate Modifications menu** can still
intentionally edit local Roblox resources and allowlisted FastFlag presets;
custom FastFlags on macOS are delivered through the proxy only.

The macOS integration is experimental. Native Metal passthrough is incomplete,
and long-term stability, rendering fidelity, and performance have not been
established across Roblox releases or Intel Macs. Users must start Roblox
**inside Fleasion**; a regular browser/LaunchServices launch is not owned by
Fleasion and cannot provide its TLS secrets to the proxy.

## Runtime setup

Fleasion launches its verified pinned `rosemary` binary with:

| Setting | Value | Reason |
|---|---|---|
| `ROSEMARY_PREFIX` | Fleasion-owned dedicated prefix | Guest system/framework identity |
| `ROSEMARY_PREFIX_HOME` | `host` | Reuse the existing Roblox user data |
| `ROSEMARY_OBJC` | `builtin` | Prevent host Objective-C runtime identity |
| `ROSEMARY_LIBC` | `builtin` | Use guest-aware libc shims |
| `ROSEMARY_BUNDLED` | `1` | Use Rosemary's bundled frameworks |
| `ROSEMARY_METAL_BACKEND` | `native` | Wrap the host Metal API in the builtin guest runtime |
| executable argument | `run --native /Applications/Roblox.app` | Execute the matching ARM64 or x86-64 code slice natively |

When the Modifications FPS cap is explicitly enabled and greater than 60,
managed launches also set `ROSEMARY_SCREEN_REFRESH_RATE` to that cap and
`ROSEMARY_METAL_PRESENTATION_MODE=immediate`. This disables native Metal display
synchronization on Rosemary revisions containing upstream PR #320. Default,
caps of 60 FPS or less, and disabled modifications leave Rosemary's normal
behavior unchanged. The changes take effect on the next managed launch,
alongside the XML cap.

The `--native` execution backend does **not** enable native Objective-C; those
are independent choices. The prefix is provisioned and verified before starting
the player. Rosemary itself may fall back to identity mode if prefix setup
fails **after** the Fleasion check: this is an upstream limitation and needs
additional validation if a strict isolation guarantee is required.

Roblox's official updater may temporarily run natively during updates. Fleasion
reads Roblox's own new Player log for `updateRequired TRUE` and the validated
`clientVersionUpload` GUID, terminates its owned Rosemary guest, and invokes
the official Roblox-signed native installer. It verifies the developer signing
identity and installed version, then checks that a native production-channel
Player reports `updateRequired FALSE` before starting a new managed Rosemary
session. Normal gameplay runs through the managed Rosemary process. If the
guest installed a newer verified bundle before handoff, Fleasion skips the
redundant native update and relaunches Rosemary directly.

## Memory scanning

On macOS, `libfleasion.keyscan` calls `task_for_pid()` on the **PID of the
Rosemary process Fleasion launched**, enumerates private readable/writable
regions with `mach_vm_region()`, and reads them through
`mach_vm_read_overwrite()`. The existing Rust `RosemaryScanner` validates
candidate OpenSSL connections cryptographically and retains bounded hints for
subsequent lookups. No Rosemary-specific IPC, dedicated modified Rosemary
runtime, or manual permission changes to SIP are needed.

`task_for_pid` is not permitted by default for unsigned/ad-hoc Rosemary. The
macOS signing entitlement is indispensable: merely being the parent process
does not grant a Mach task port. Allowing debugging also allows other
appropriately authorized macOS processes to inspect Rosemary, which must be
considered in the release's security model.

## CI, publishing, and pinning

`.github/workflows/rosemary-upstream-macos.yml` uses a **specific upstream Git
SHA**, fetches it from `microlift/rosemary`, builds it on macOS ARM64 and Intel
runners, ad-hoc-signs `get-task-allow`, and packages both architectures with a
manifest and cryptographic checksums. No fork patches are applied. MoltenVK is
bundled as a verified diagnostic fallback, but native Metal is the default.
Dependency retrieval uses system Git, a ten-minute fetch timeout, and an
architecture- and lockfile-keyed Cargo source cache saved before compilation.
Release compilation uses `--locked --offline`, without reusing compiled
binaries. A stalled fetch therefore cannot occupy a runner for hours.

1. Manually run `Build pinned upstream Rosemary for macOS` with
   **Publish = false**. By default it compiles both architectures and retains
   candidate artifacts for 90 days. To reuse an unchanged architecture instead,
   enter the previous candidate run ID in **Reuse ARM64 run ID** and/or
   **Reuse x86_64 run ID**. A blank field means *build this architecture*;
   supplying both IDs avoids macOS build runners entirely. Reuse accepts a
   successful architecture job even when its overall workflow failed because
   the other architecture failed. Before copying its bytes unchanged into the
   new candidate run, CI checks source workflow provenance, successful job
   conclusion, upstream commit, architecture, checksums, manifest identity,
   and archive contents. Record the *new* complete candidate run ID.
2. Live-test the actual ARM64/Intel candidates: Mach task access, memory
   mapping, TLS key recovery, proxying, Metal rendering, updater behavior, and
   correct prefix identity. Passing Linux unit tests alone does not confirm
   macOS compatibility.
3. Run **the same manual workflow** with **Publish = true**, supplying the
   validated **candidate run ID**. This skips build and reuse jobs, verifies
   the complete candidate run and both architecture artifacts (regardless of
   which original runs they were built in), and publishes their **identical bytes**
   to a commit-specific release (tag `fleasion-rosemary-<12-char SHA>`) in
   [fleasion/fleasion-rosemary](https://github.com/fleasion/fleasion-rosemary),
   which keeps them out of Fleasion's own releases. Existing releases are never
   overwritten or deleted, as old Fleasion versions keep their original pins.
4. Populate `PINNED_ARCHIVE_SHA256` and `PINNED_MANIFEST_SHA256` in
   `macos/rosemary/installer.py` from the published release's SHA256SUMS.
   Also set `PINNED_RELEASE_GENERATION` to its candidate GitHub Actions run ID,
   so a later Fleasion application update never silently downgrades a runtime.
   The source commit and release tag must match the CI build. Publish a
   reviewed Fleasion update that pins those exact release artifacts.

Publishing a new Rosemary release does **not** automatically update installed
runtimes or change the pinned hashes in already-distributed Fleasion builds.
Fleasion's separate signed-update pointer and opt-in prompt (below) provide
runtime-only emergency upgrades once the signed index is published.

The installer fails closed if configured digest pins are missing. Its default
pins now identify the verified and published upstream `ceba90a91a01` candidate
(run `50922390859`); a user can still opt into a newer Ed25519-signed Rosemary
runtime without updating Fleasion. Installation verifies the release manifest,
its SHA256, binary and MoltenVK hashes, and the code signature before writing
to the user-specific runtime path.

## Optional Rosemary-only emergency updates

For a user who has Fleasion open on macOS, a **single background check after
startup** reads an Ed25519-signed update pointer from the repository's
`main` branch:

`https://raw.githubusercontent.com/fleasion/Fleasion/main/rosemary-updates/latest.json`

The client embeds the Ed25519 public key, verifies the signature before
trusting any release commit, URL, or checksum, and validates the exact
release tag and SHA-256 hashes for both macOS architectures. The pointer's
monotonic `generation` is the GitHub Actions **candidate build run ID**.

- If newer signed metadata exists, Fleasion asks **Download Update** or
  **Later** on startup. Declining does nothing; the reminder returns on a
  subsequent Fleasion startup. The check is off the UI thread and waits
  until other modal startup dialogs close.
- If a Roblox session is already running when the check finishes, the
  reminder is deferred until the next Fleasion startup, rather than
  interrupting gameplay.
- Consent downloads and verifies the new pinned runtime in a **new
  commit-specific directory**. Only after successful installation is the
  signed selection saved atomically. Running Rosemary processes are not
  replaced; the next managed Roblox launch uses the chosen runtime.
- On subsequent starts the saved signed selection and the installed binary
  are reverified. Invalid metadata, tampered files, failed downloads, and
  older signed generations do not change the selected executable.
- Existing Fleasion app builds can receive a Rosemary-only fix this way,
  without recompiling Fleasion. A newly released *Fleasion app* still has
  its own independently pinned fallback Rosemary build.

### Releases token (one-time administrator operation)

The publish job needs a token for `fleasion/fleasion-rosemary`, since the
workflow's own token only reaches this repository. Create a fine-grained
personal access token with `fleasion` as its resource owner, access to only
that repository and **Contents: Read and write**, then save it as the
repository secret `ROSEMARY_RELEASES_TOKEN`:

```sh
gh secret set ROSEMARY_RELEASES_TOKEN --repo fleasion/Fleasion
```

The publish job stops before doing anything if the token is missing, has
expired, or belongs to someone who can't write to that repository.

### Signing key setup (one-time administrator operation)

The public key is embedded in
`src/fleasion/utils/macos/rosemary/updates.py`. **The private key must not
be committed to the Git repository.** The locally generated private key is
stored at `~/.local/share/fleasion-rosemary-signing/update-signing-key.pem`
with permissions `0600`. Back it up securely before relying on this update
channel; losing the key prevents signing future runtime recommendations
without shipping a new Fleasion app with a rotated public key.

Before publishing an update, configure the GitHub Actions repository secret
`ROSEMARY_UPDATE_SIGNING_KEY_B64` with the **base64-encoded contents** of
that PEM file. For example, after verifying the repository and key path:

```sh
base64 -w 0 ~/.local/share/fleasion-rosemary-signing/update-signing-key.pem \
  | gh secret set ROSEMARY_UPDATE_SIGNING_KEY_B64 --repo fleasion/Fleasion
```

The publish job refuses to proceed if the secret is missing or its public
key does not match the baked-in trust anchor. The signature is checked in CI,
and the publish job updates the signed pointer only **after** publishing
the exact candidate artifacts from the reviewed run. Pointer updates use a
commit to `main` instead of replacing immutable releases. The GitHub Actions
token needs permission to update the signed pointer file on `main`. Do not
manually edit the pointer without a valid signature.

**Current status (2026-12-04):** The GitHub Actions signing secret is
configured. The signed `rosemary-updates/latest.json` pointer is published on
`main` and its signature and all release checksums have been independently
verified. The opt-in startup checker and installer have unit/Qt coverage. A
future higher-generation Rosemary release will trigger the consent prompt;
the currently bundled revision and the published pointer have the same
generation, so they correctly do not generate an update reminder.

## Local validation record (2026-12-04)

The following checks passed on an Apple M2 Mac running macOS 27.2.1,
using the unmodified pinned source commit and a signed, task-inspectable
Rosemary executable:

- The Rust Mach memory backend enumerated the running Rosemary process,
  located a guest heap sentinel, and recovered it exactly. macOS rejected
  the same probe without the `get-task-allow` entitlement.
- The native `libfleasion` Rust test suite passed, and live Roblox memory
  scanning recovered TLS connection secrets from a real running Player.
- The actual Env Proxy decrypted 40 live Roblox HTTP requests and forwarded
  24 responses carrying a temporary, test-only HTTP header modification.
- Roblox reached native Metal rendering; actual game screenshots showed the
  home screen and a rendered game lobby. Extended graphics stability is
  *not* established.
- The pinned installer passed local tampering/manifest tests and an actual
  fresh download from the published GitHub prerelease, with verified hashes,
  code signing, binary execution, and reuse of the installed runtime.
- The native ARM64 `.app` built successfully. A local **Universal2** `.app`
  and ZIP also built, passed architecture and code-signature checks, and
  launched their frozen Python entrypoints on both ARM64 and x86-64 (Rosetta).
  The x86-64 native Rust module imports successfully under Rosetta.
- macOS-specific and related Python tests passed; the full Fedora Python
  suite and Rust tests passed. Custom FastFlags are delivered through the
  proxy and do not seed macOS ClientSettings files.
- **Live Roblox Player updater (2026-12-04):** A signed old Player
  `0.747.0.7471481` downloaded from Roblox's official CDN was temporarily
  installed, and the real Fleasion/Rosemary loop recognized Roblox's
  `updateRequired TRUE` and `clientVersionUpload` GUID. The native official
  installer (signed by Roblox's team `2CFABCH843`) installed the verified
  `0.749.0.7491426` build, native Roblox on production reported
  `updateRequired FALSE`, and Fleasion relaunched Rosemary with the new
  Player (`CURRENT`, running). This succeeded without manual intervention
  on the final run; test log:
  `~/Developer/Rosemary/tmp/fleasion-updater-live-20261204/logs/live-updater-test-sixth-automatic.log`.
  The user's current app was backed up before each attempt and its signing
  was verified after the test. A prior attempt showed `SIGTERM` alone could
  leave the managed Rosemary process alive; explicit termination now waits
  and escalates only the owned process group if needed.

For reproducible local Universal2 builds, **use matching uv-managed CPython
3.15 distributions on both architectures** and target macOS 14.4 or newer.
Mixing Homebrew's framework-based ARM64 Python with uv's managed x86-64
Python leaves ARM64-only standard-library extensions in the merged bundle;
this mismatch was found and corrected during local validation. The
final Universal2 bundle passed both architecture entrypoint checks.

**Release validation:** Both GitHub Actions runner builds completed and
were compared byte-for-byte with the immutable published prerelease. The
signed pointer and the four bundled SHA-256 pins match those artifacts;
ARM64 installation from a fresh configuration was tested live. The Roblox
updater handoff and return to Rosemary were also tested successfully with an
older officially signed Player. A signed-in session and game screenshots
were observed on an Apple Silicon Mac. **Remaining limitations:** extended
stability/performance testing, live opt-in prompt against a genuinely newer
Rosemary release, and native Intel-Mac gameplay (beyond Rosetta execution)
have not been validated.

## Live verification checklist

- Verify target platform and code-signing entitlement with `codesign`.
- Launch a synthetic child inside unmodified signed Rosemary and read its
  known heap bytes from Fleasion's Rust process memory backend.
- Launch real Roblox from Fleasion with the indicated runtime configuration.
- Confirm the desired `ROSEMARY_PREFIX` remains active and the builtin runtime
  is selected; manually inspect logs if upstream falls back to identity mode.
- Recover an actual TLS 1.3 client random and its verified key material, then
  confirm authenticated proxy traffic and fast subsequent scans.
- Exercise Roblox joining, shader loading, Metal presentation, UI, and crashes;
  check resource usage over extended gameplay, not only a startup screenshot.
- Exercise update handoff and relaunch, Gatekeeper first-launch behavior,
  Intel if available, and failure messages for an unsigned/no-entitlement binary.

# Linux Roblox client support

Fleasion treats every Roblox client as its own choice: **Sober**, **Quadra**,
**Nutmeg**, **Stud**, **Mocktail**, **Nightcap**, **Nightcap Mac** and
**Cordial**. Quadra, Nutmeg and Stud each start their own copy of macOS Roblox
through Rosemary, so they share the code described here but have separate
bundles, prefixes and accounts. **Rosemary** stands for a Roblox.app that none
of them manages, which is found while it runs or through the paths in Settings.
Settings marks the clients that are running or not installed, and names the one
Auto currently stands for.

Explicitly selecting an unavailable client does not fall back to another. The
one exception is Rosemary, which used to cover all launchers: a saved Rosemary
choice still accepts any of them.

## Discovery

- **Sober:** Fleasion runs `flatpak info org.vinegarhq.Sober` to confirm the
  installation. Leftover Flatpak data directories do not count as installed.
  Running processes are checked against Sober's Flatpak cgroup.
- **Mocktail, Nightcap, Cordial:** found as a Flatpak in the same way, or as a
  program on `PATH`. Native ones keep their folders in the user's XDG ones.
  Cordial can also run macOS Roblox through its own Rosemary, and a Player from
  Cordial's folder counts as Cordial.
- **Nightcap Mac:** found as a Flatpak, as `nightcap` on `PATH`, or through the
  app menu entry its AppImage adds. It loads macOS Roblox into its own process,
  so a Player is a `nightcap` process that has `Contents/MacOS/RobloxPlayer`
  mapped. Its launcher and Studio never do.
- **Quadra, Nutmeg, Stud:** found through their Player builds and desktop
  entries, natively and in their Flatpaks. A desktop entry whose program was
  deleted, such as a moved AppImage, does not count.
- **Running Players:** Fleasion inspects native Rosemary launch arguments in
  `/proc`, identifying a **Roblox.app** bundle that contains
  `Contents/MacOS/RobloxPlayer` and `Contents/Resources/ssl/cacert.pem`. Its
  folder tells which launcher it belongs to. Studio, crash handlers, and other
  Rosemary guests are excluded.

Auto prefers the client opened last, then the one that was running most
recently, then the one that opens Roblox links, then one that is signed in. Once
Env Proxy is armed, that session's chosen client remains selected until the
proxy is stopped, the setting is changed or another client starts.

## Prefixes

The prefix is taken from the first of these that applies:

1. The prefix set in Fleasion's Settings. Stud ignores it, since it always uses
   its own.
2. `ROSEMARY_PREFIX` of the running Player.
3. The launcher's own settings:
   - **Quadra** stores a name in `prefix` in `quadra/config.toml`. `Quadra` is
     `quadra/prefix`, `Rosemary default` is Rosemary's default, and other names
     are folders in `quadra/prefixes`. Variables set in Quadra win over it.
   - **Nutmeg** stores a path in `prefix_path` in `nutmeg/config.json`, and may
     point at a Butter bottle, whose settings then apply. A bottle can name a
     prefix elsewhere in `prefix` of its `bottle.toml`.
   - **Stud** always uses `stud/prefix`.
4. Rosemary's default, `rosemary/prefixes/default` in the user's data folder.

## Accounts

Fleasion collects the logins of every installed client, of Rosemary prefixes
that no client has selected, and of its own Account Manager, and asks Roblox
which still work. Web requests such as asset downloads use the selected client's
login, or another working one when it has none. Joins by Job ID and the username
spoofer only use the selected client's, because they concern the account that is
playing. Logins are never copied from one client to another.

## Launch and proxy behavior

Sober launches through `flatpak run`; its Env Proxy is configured using an
app-scoped Flatpak override and removed when Fleasion stops or changes
clients. Rosemary continues to start through Nutmeg or any other normal
launcher. While Env Proxy is active, Fleasion watches for **new** Rosemary
Player processes, captures their exact argv (including one-time join URLs)
and inherited environment, and replays them with Fleasion's proxy settings.
It does not require switching launchers. Studio, helper
processes and Players already open when Fleasion starts are not interrupted.

Quadra, Nutmeg, Stud and Cordial can run a **launch wrapper** around Roblox, and
Fleasion adds itself to it. The wrapper never changes and holds no proxy address. It reads a
file in `$XDG_RUNTIME_DIR` that Fleasion keeps locked while Env Proxy is active,
and starts Roblox as it is when that file is missing or no longer
locked. A crash or a killed Fleasion therefore leaves nothing behind. The
variables reach Roblox alone, through `ROSEMARY_ENVIRON`. Cordial's Android
Roblox has no Rosemary and takes them directly. Stud starts Studio with the same
wrapper, which leaves it alone.

Launchers read their settings once and later save all of them, so Fleasion waits
until they are closed before it adds the wrapper, and shows a notice. The wrapper
can be turned off in **Settings**, which also removes it.

Without the wrapper, a Player from Nutmeg or a browser is replayed as above. One
that Quadra started keeps running without the proxy, because Quadra takes a
replay for a crash, and turns off mods it hasn't seen working yet when Roblox
crashes early. Stud is closed and opened again with the same join link. Its
Rosemary services keep running if Studio may be using them, since stopping them
would close Studio too.

Mocktail and Nightcap have no launch wrapper. A native one is replayed, unless it
was opened with a join link: both overwrite the link in memory once they have
read it, so it can't be repeated, and the game is left running without the proxy.

Versions up to 2.5.1 added proxy variables to the settings of both launchers. Any
that are still there are removed when Fleasion starts.

Nutmeg monitors startup for five seconds. For positively identified Nutmeg
launches, Fleasion suspends the original Player until that grace period
ends, then replays it without making Nutmeg report a spurious startup failure.
If Fleasion exits during that interval, the original Player is resumed.
Direct launches from Fleasion are also supported and receive the proxy
environment without the watcher. No global system proxy settings are changed.

The macOS Player must **honor** the inherited variables for Env Proxy routing
to work. A live Nutmeg/Rosemary test confirmed successful process replay and
proxy variable inheritance, but the Player continued connecting directly
to Roblox over port 443. Rosemary's CFNetwork compatibility functions
report no system proxy, and its native network paths may bypass conventional
proxy variables. Therefore cache scraper/replacer interception in Env Proxy
mode remains unverified until Rosemary's guest networking is adjusted or
another routing method is used. This is distinct from live TLS secret recovery.

Linux hosts-file interception and system trust installation have separate
privilege requirements. Network interception over Rosemary must be verified
with a live launch before treating Env Proxy/TLS behavior as confirmed.


## Nightcap Mac

Nightcap Mac takes the proxy from `NIGHTCAP_HTTP_PROXY_*` variables, which win
over its own settings. Its Flatpak gets them through a Flatpak override while
Fleasion runs, and a native one gets them when Fleasion starts the game. A game
is never replayed, so choose Nightcap Mac under **Settings > Client** rather than
**Auto**, and open Fleasion before the game. The Flatpak's Studio also connects
through the proxy while Fleasion runs, but Fleasion only passes its traffic on.

A native game opened from the browser or Nightcap Mac's own launcher doesn't get
the variables. To use Fleasion with those as well, set **Settings > Network >
Fixed proxy** in Nightcap Mac to `127.0.0.1:58443`:

- Only do this in Env Proxy mode, and clear it when you don't use Fleasion.
  Roblox can't connect through it while Fleasion is closed.
- Linux often lets only the program that started a game read its memory, which
  Fleasion needs. Versions after 0.3.3 allow it for the fixed proxy as well.

Fleasion doesn't change Nightcap Mac's settings or read its sign-in. Texture
replacements go to `mods/files` in its data folder, which it reads in place of
Roblox's own files.

## Native macOS Player cookies

Fleasion can read the Player cookie file under a prefix's
root/Users/<user>/Library/Cookies directory. The reader accepts only a non-expired secure
.ROBLOSECURITY cookie scoped to roblox.com and refuses symbolic links,
hard links, foreign-owned files, and oversized files. It never writes to
the macOS cookie store or opens Roblox Studio's separate cookie file.
It does not change the file permissions; owners should restrict any
world-readable cookie file.

## TLS splice startup check

The live TLS splice transport uses a CONNECT/upstream TCP startup check,
not a synthetic TLS 1.2 handshake. Real TLS 1.3 session interception
requires secrets from a running Roblox Player, so successful startup
does not prove key recovery or decryption. Validate both in a live
end-to-end test.


## Rosemary cache clearing and account/subplace launches

The Settings and Miscellaneous Clear Cache actions, along with the configured
automatic clear-on-launch/exit routines, use the same Linux delete-cache API.
For Rosemary, this resolves the Nutmeg guest home and deletes only known
Roblox storage entries: rbx-storage.db and its WAL/SHM/journal sidecars,
rbx-storage.id, rbx-storage, rbx-storage-sc, and Player-specific named
directories in Library/Caches. It preserves the cookie store, ClientSettings,
Studio preferences, installed plugins, and Studio autosaves. The Player is
closed first, but deletion aborts if Rosemary Studio is detected because both
may share the same storage database. Symlink targets are refused. No real
user cache is deleted by the regression tests.

Cookie discovery, cache deletion, and global settings
(`Library/Roblox/GlobalBasicSettings_13.xml`) all use the prefix described
above. A missing or
unverifiable guest cache root causes a clear-cache abort, not a guessed
deletion. Direct launches use the resolved prefix and guest home; proxy
replays preserve the original launch's prefix.

Account Manager's "Use for Fleasion launches" selection on Rosemary does not
rewrite the guest Player's local cookie. Subsequent selected-account launches
use the saved account to obtain an authentication ticket. If a ticket cannot
be obtained, the launch fails rather than launching a different account.
The Subplace Joiner uses this selected account (when available), including
for the root-place pre-seed step. Joining a specific Job ID uses an
authentication-ticket URI that preserves the gameId; without a valid ticket,
it fails rather than silently joining a random server. Ordinary joins
without a selected account or Job ID continue using a normal Roblox deeplink.
These paths are covered by synthetic tests but still need live Player
validation. Rosemary multi-instance launching is not implemented.


## Live TLS default and interception routing

For the selected Rosemary client, the proxy now selects live TLS splice at
startup even before the Player process exists. This prevents an accidental
fallback to the older certificate-injection server when Fleasion starts first.
Windows also defaults to splice; FLEASION_SPLICE=0 explicitly enables the
legacy CA path for compatibility/testing. Live TLS still requires the native
session-secret extractor and a real client connection.

With splice active, startup bypasses Roblox cacert.pem modification and
CA trust-store installation. Launch-time certificate repair, monitoring,
and CA-driven restarts are also bypassed. Fleasion currently still prepares
legacy self-signed test certificates during shared proxy construction, but
those are not installed into the Roblox client or used for splice decryption.

Transport and routing are independent:

- Env Proxy routes new launches only when the Player's network libraries
  honor the inherited variables. Fleasion automatically replays new Nutmeg/
  Rosemary launches with those variables; already-running Players are
  unchanged. On current Rosemary, variable inheritance alone did not route
  Roblox asset traffic through Fleasion during the live test.
- Hosts-file routing uses managed DNS entries and a port-443 TCP relay,
  without relying on environment variables. This needs the Linux privileged
  helper. With splice enabled, relay checks verify TCP connectivity instead
  of synthetic TLS handshakes, and do not require CA trust.
- Live TLS splice reads actual client-generated TLS 1.3 secrets and decrypts
  the routed encrypted traffic. It does not redirect traffic itself. A
  log entry for live decrypted application traffic appears only after the
  first authenticated application record is decrypted for a host.

Sober and other Android backends retain their existing detection behavior.
Native macOS key recovery is not implemented by the current Linux/Windows
key provider; this Rosemary-specific default does not establish support for
native macOS.


## Env Proxy delivery and live-session diagnostics

For a Rosemary launch while Fleasion's Env Proxy override is armed,
Fleasion uses the detected native Rosemary executable and Roblox.app directly,
not gtk-launch. The desktop activation handoff may drop the caller's proxy
environment. The direct launch preserves both uppercase and lowercase proxy
variables and avoids inheriting a Nutmeg-specific NO_PROXY list that would
exclude clientsettings hosts. It does not execute Nutmeg's pre-launch update
stage: update the client separately through Nutmeg as needed.

A new Player launched from Nutmeg, a desktop shortcut, or another
application is intercepted and replayed to inherit Fleasion's per-launch
Env Proxy variables. The Linux adopted-Player lifecycle inspects the
selected Rosemary process environment without logging cookies or tokens.
If HTTPS_PROXY is absent or points to another endpoint, it reports an
unrouted Player instead of claiming successful interception. An
already-running process is not restarted automatically.

The explicit-proxy splice listener now waits for a first TLS record before
starting secret recovery. A CONNECT-only startup probe closes immediately
without producing a misleading 20-second TLS splice timeout. Live TLS
decryption is confirmed only after an authenticated application record is
processed. Reading process memory and validating stored TLS secrets alone
does not show that connections were routed through Fleasion.

For a Player whose network stack ignores Env Proxy, Hosts File mode
(plus the Linux privileged port-443 helper) is the available routing
alternative. A local CA is unnecessary when live TLS splice is active.

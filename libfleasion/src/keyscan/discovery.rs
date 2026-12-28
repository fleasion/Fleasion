//! Finding each Linux client's player process in `/proc`
//!
//! Every walker reads a directory laid out like `/proc`, so tests run it
//! against a fake tree. Fleasion must never pick up Roblox Studio, a zombie
//! or a process that only mentions a client on its command line.

use std::fs;
use std::path::{Path, PathBuf};

#[cfg(feature = "python")]
use pyo3::prelude::*;

use super::procfs::without_deleted_mark;

/// Sober runs in a Flatpak whose cgroup names its app ID
const SOBER_CGROUP: &str = "org.vinegarhq.sober";

/// Sober's game thread group is named `Main`, which outranks any helper
const SOBER_MAIN_BONUS: u64 = 1_000_000_000;

/// A community Android player for Linux
#[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum Client {
    /// Cordial, which runs `cordial-run`
    Cordial,
    /// Nightcap, which runs a `mocktail` engine of its own
    Nightcap,
    /// Mocktail
    Mocktail,
}

impl Client {
    /// Every community player
    pub const ALL: [Self; 3] = [Self::Cordial, Self::Nightcap, Self::Mocktail];

    /// The client's name, as Fleasion's client keys spell it
    pub const fn name(self) -> &'static str {
        match self {
            Self::Cordial => "cordial",
            Self::Nightcap => "nightcap",
            Self::Mocktail => "mocktail",
        }
    }
}

const NIGHTCAP_FLATPAK_CGROUP: &str = "app-flatpak-io.github.CoderDayton.nightcap-";
const MOCKTAIL_FLATPAK_CGROUP: &str = "app-flatpak-space.bigrat.mocktail-";
const FLATPAK_CGROUP: &str = "app-flatpak-";
const NIGHTCAP_DESKTOP_ID: &str = "io.github.CoderDayton.nightcap.desktop";
const MOCKTAIL_DESKTOP_ID: &str = "space.bigrat.mocktail.desktop";

/// The data directories searched when `XDG_DATA_DIRS` is unset or empty
pub const DEFAULT_DATA_DIRS: [&str; 2] = ["/usr/local/share", "/usr/share"];

/// The data directories an `XDG_DATA_DIRS` value lists, or
/// [`DEFAULT_DATA_DIRS`] when it is unset or lists none
pub fn data_dirs(xdg_data_dirs: Option<&str>) -> Vec<PathBuf> {
    let listed: Vec<PathBuf> = xdg_data_dirs
        .unwrap_or_default()
        .split(':')
        .filter(|root| !root.is_empty())
        .map(PathBuf::from)
        .collect();
    if listed.is_empty() {
        return DEFAULT_DATA_DIRS.map(PathBuf::from).to_vec();
    }
    return listed;
}

/// One numbered entry of a `/proc`-like directory
struct Entry {
    pid: u32,
    path: PathBuf,
}

impl Entry {
    fn read(&self, name: &str) -> Option<String> {
        let bytes = fs::read(self.path.join(name)).ok()?;
        return Some(lossy(&bytes));
    }

    /// The command line with its separators as spaces, in lowercase
    fn cmdline(&self) -> Option<String> {
        let mut bytes = fs::read(self.path.join("cmdline")).ok()?;
        for byte in &mut bytes {
            if *byte == 0 {
                *byte = b' ';
            }
        }
        return Some(lossy(&bytes).to_lowercase());
    }

    /// The command line's arguments, without empty ones
    fn args(&self) -> Option<Vec<String>> {
        let bytes = fs::read(self.path.join("cmdline")).ok()?;
        return Some(
            bytes
                .split(|&byte| byte == 0)
                .filter(|arg| !arg.is_empty())
                .map(lossy)
                .collect(),
        );
    }

    /// The name of the running executable in lowercase, even once an update
    /// replaced its file, or empty when it cannot be read
    fn exe_name(&self) -> String {
        fs::read_link(self.path.join("exe"))
            .ok()
            .and_then(|target| {
                target
                    .file_name()
                    .map(|name| without_deleted_mark(&name.to_string_lossy()).to_lowercase())
            })
            .unwrap_or_default()
    }

    fn is_zombie(&self) -> Option<bool> {
        return Some(self.read("status")?.contains("State:\tZ"));
    }

    /// Resident pages, from the second field of `statm`
    fn resident_pages(&self) -> Option<u64> {
        let statm = self.read("statm")?;
        return match statm.split_whitespace().nth(1) {
            Some(field) => field.parse().ok(),
            None => Some(0),
        };
    }

    #[cfg(unix)]
    fn owner(&self) -> Option<u32> {
        use std::os::unix::fs::MetadataExt;

        return fs::metadata(&self.path).ok().map(|metadata| metadata.uid());
    }

    #[cfg(not(unix))]
    fn owner(&self) -> Option<u32> {
        None
    }
}

/// Decode text, dropping bytes that are not UTF-8
fn lossy(bytes: &[u8]) -> String {
    String::from_utf8_lossy(bytes).replace('\u{FFFD}', "")
}

/// Every numbered entry, or none when the directory cannot be listed
fn entries(proc_root: &Path) -> Vec<Entry> {
    let Ok(listing) = fs::read_dir(proc_root) else {
        return Vec::new();
    };
    return listing
        .flatten()
        .filter_map(|item| {
            let name = item.file_name();
            let name = name.to_str()?;
            if !name.bytes().all(|byte| byte.is_ascii_digit()) {
                return None;
            }
            let pid = name.parse().ok()?;
            return Some(Entry {
                pid,
                path: item.path(),
            });
        })
        .collect();
}

/// The app bundles Roblox ships the macOS player in. Studio's is
/// `RobloxStudio.app`
const PLAYER_BUNDLES: [&str; 2] = ["RobloxPlayer.app", "Roblox.app"];

/// The player's executable inside its bundle
const PLAYER_EXECUTABLE: &str = "/Contents/MacOS/RobloxPlayer";

/// Whether a command line is Rosemary running the player: `rosemary`, then
/// `run` or nothing, then options, then the player's bundle or executable
fn runs_rosemary_player(args: &[String]) -> bool {
    let Some((program, rest)) = args.split_first() else {
        return false;
    };
    if program.rsplit('/').next() != Some("rosemary") {
        return false;
    }
    let mut rest = rest.iter().map(String::as_str).peekable();
    rest.next_if_eq(&"run");
    let Some(target) = rest.find(|arg| !arg.starts_with("--")) else {
        return false;
    };

    let target = target.trim_end_matches('/');
    let bundle = target.strip_suffix(PLAYER_EXECUTABLE).unwrap_or(target);
    let name = bundle.rsplit('/').next().unwrap_or_default();
    return PLAYER_BUNDLES.contains(&name);
}

/// The macOS player under Rosemary with the most resident memory, never
/// Roblox Studio
pub fn find_rosemary(proc_root: &Path) -> Option<u32> {
    let mut best: Option<(u64, u32)> = None;
    for entry in entries(proc_root) {
        // Fleasion must never intercept or modify Roblox Studio
        if !entry.args().is_some_and(|args| runs_rosemary_player(&args)) {
            continue;
        }
        if entry.is_zombie() != Some(false) {
            continue;
        }
        let Some(rss) = entry.resident_pages() else {
            continue;
        };
        best = best.max(Some((rss, entry.pid)));
    }
    return best.map(|(_, pid)| pid);
}

fn is_sober(entry: &Entry) -> bool {
    if entry
        .read("cgroup")
        .is_some_and(|cgroup| cgroup.to_lowercase().contains(SOBER_CGROUP))
    {
        return true;
    }
    return entry.exe_name() == "sober";
}

/// Sober's game process: its `Main` thread group, then the most resident
pub fn find_sober(proc_root: &Path) -> Option<u32> {
    let mut best: Option<(u64, u32)> = None;
    for entry in entries(proc_root) {
        if !is_sober(&entry) || entry.is_zombie() != Some(false) {
            continue;
        }
        let (Some(comm), Some(rss)) = (entry.read("comm"), entry.resident_pages()) else {
            continue;
        };
        let bonus = if comm.trim().eq_ignore_ascii_case("main") {
            SOBER_MAIN_BONUS
        } else {
            0
        };
        best = best.max(Some((rss + bonus, entry.pid)));
    }
    return best.map(|(_, pid)| pid);
}

/// Which community player a process runs, telling Nightcap's `mocktail`
/// binary apart from Mocktail's. `native_nightcap` decides between native
/// packages, which cannot coexist
fn client_identity(
    entry: &Entry,
    cmdline: &str,
    exe: &str,
    native_nightcap: &mut impl FnMut() -> bool,
) -> Option<Client> {
    let first_arg = cmdline.split(' ').next().unwrap_or_default();
    let first_arg = first_arg.rsplit('/').next().unwrap_or_default();
    if exe == "cordial-run" && first_arg == "cordial-run" {
        return Some(Client::Cordial);
    }
    if exe != "mocktail" || first_arg != "mocktail" {
        return None;
    }
    let cgroup = entry.read("cgroup").unwrap_or_default();
    if cgroup.contains(NIGHTCAP_FLATPAK_CGROUP) {
        return Some(Client::Nightcap);
    }
    if cgroup.contains(MOCKTAIL_FLATPAK_CGROUP) {
        return Some(Client::Mocktail);
    }
    if cgroup.contains(FLATPAK_CGROUP) {
        // Unknown Flatpak engines are never silently attributed to Mocktail
        return None;
    }
    return Some(if native_nightcap() {
        Client::Nightcap
    } else {
        Client::Mocktail
    });
}

/// The resident pages of a live process that has libroblox mapped
fn active_libroblox_rss(entry: &Entry) -> Option<u64> {
    if entry.is_zombie()? || !entry.read("maps")?.contains("libroblox") {
        return None;
    }
    return entry.resident_pages();
}

/// A community Android player's process and the client it runs
#[cfg_attr(
    feature = "python",
    pyclass(module = "libfleasion.keyscan", frozen, eq)
)]
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct AndroidProcess {
    /// The process ID
    pub pid: u32,
    /// The client running the player
    pub client: Client,
}

/// The community Android player owned by `uid` with the most resident
/// memory, among `targets`
pub fn find_android(
    proc_root: &Path,
    uid: u32,
    targets: &[Client],
    mut native_nightcap: impl FnMut() -> bool,
) -> Option<AndroidProcess> {
    // The desktop files are read at most once per walk
    let mut cached: Option<bool> = None;
    let mut native = || *cached.get_or_insert_with(&mut native_nightcap);

    let mut best: Option<(u64, u32, Client)> = None;
    for entry in entries(proc_root) {
        if entry.owner() != Some(uid) {
            continue;
        }
        let Some(cmdline) = entry.cmdline() else {
            continue;
        };
        let exe = entry.exe_name();
        let Some(client) = client_identity(&entry, &cmdline, &exe, &mut native) else {
            continue;
        };
        if !targets.contains(&client) {
            continue;
        }
        let Some(rss) = active_libroblox_rss(&entry) else {
            continue;
        };
        best = best.max(Some((rss, entry.pid, client)));
    }
    return best.map(|(_, pid, client)| AndroidProcess { pid, client });
}

/// Whether a native Nightcap package is installed: its desktop file runs
/// the `mocktail` binary outside Flatpak, where no Mocktail desktop file
/// sits beside it, among the desktop files under `home` and the `data_dirs`
pub fn native_nightcap_desktop(home: &Path, data_dirs: &[impl AsRef<Path>]) -> bool {
    let mut roots = vec![home.join(".local/share/applications")];
    roots.extend(
        data_dirs
            .iter()
            .map(|root| root.as_ref().join("applications")),
    );
    for root in roots {
        if root.join(MOCKTAIL_DESKTOP_ID).is_file() {
            continue;
        }
        let Ok(contents) = fs::read_to_string(root.join(NIGHTCAP_DESKTOP_ID)) else {
            continue;
        };
        // Ignore Flatpak-exported desktop files that still name the app ID
        if contents.lines().any(|line| {
            line.starts_with("Exec=") && line.contains("mocktail") && !line.contains("flatpak")
        }) {
            return true;
        }
    }
    return false;
}

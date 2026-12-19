// $CONFIG/shardx-launcher/: settings.json, proxies.json, bookmarks.json, and
// under data_root() — profiles/, user-data/, extensions/, trash/.
//
// data_root() is movable to another disk from Settings; the config files stay
// put, since that is where the new location is recorded.

use anyhow::Result;
use std::path::{Path, PathBuf};
use std::sync::{OnceLock, RwLock};

/// Name of the portable data folder (beside the exe, or at the workspace root in dev).
pub const PORTABLE_DIR_NAME: &str = "portable-data";

/// Portable data root: checks `SHARDBROWSER_PORTABLE_DIR`, then `<exe_dir>/portable-data`,
/// or `<workspace_root>/portable-data` when running from `src-tauri/target/...` in dev mode.
///
/// Resolved once per run: `config_root`/`local_root` call this on nearly every
/// read and write, and the lookup walks the exe's ancestors. A folder that
/// cannot be written (an installed copy under `Program Files`, a read-only
/// share) falls back to the OS's local data folder instead of failing every
/// save afterwards.
#[cfg_attr(test, allow(dead_code))]
pub fn portable_root() -> Result<PathBuf> {
    static ROOT: OnceLock<PathBuf> = OnceLock::new();
    if let Some(p) = ROOT.get() {
        return Ok(p.clone());
    }
    let resolved = resolve_portable_root()?;
    Ok(ROOT.get_or_init(|| resolved).clone())
}

/// Whether `dir` exists (or can be made) and takes a new file.
#[cfg_attr(test, allow(dead_code))]
fn writable_dir(dir: &Path) -> bool {
    if std::fs::create_dir_all(dir).is_err() {
        return false;
    }
    let probe = dir.join(format!(".write-probe-{}", std::process::id()));
    match std::fs::OpenOptions::new().write(true).create_new(true).open(&probe) {
        Ok(_) => {
            let _ = std::fs::remove_file(&probe);
            true
        }
        // Left by a run that died between the two calls: still a writable folder.
        Err(e) if e.kind() == std::io::ErrorKind::AlreadyExists => {
            let _ = std::fs::remove_file(&probe);
            true
        }
        Err(_) => false,
    }
}

#[cfg_attr(test, allow(dead_code))]
fn resolve_portable_root() -> Result<PathBuf> {
    // An explicit folder is the operator's choice: a failure to create it is reported, not hidden.
    if let Ok(env_dir) = std::env::var("SHARDBROWSER_PORTABLE_DIR") {
        let trimmed = env_dir.trim();
        if !trimmed.is_empty() {
            let p = PathBuf::from(trimmed);
            std::fs::create_dir_all(&p)?;
            return Ok(p);
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(exe_dir) = exe.parent() {
            let beside_exe = exe_dir.join(PORTABLE_DIR_NAME);
            if beside_exe.is_dir() && writable_dir(&beside_exe) {
                return Ok(beside_exe);
            }
            // In dev builds (`target/debug/...` or `target/release/...`), resolve workspace root.
            for ancestor in exe_dir.ancestors() {
                if ancestor.join("src-tauri").is_dir() && ancestor.join("package.json").is_file() {
                    let ws_data = ancestor.join(PORTABLE_DIR_NAME);
                    if writable_dir(&ws_data) {
                        return Ok(ws_data);
                    }
                    break;
                }
            }
            if writable_dir(&beside_exe) {
                return Ok(beside_exe);
            }
            eprintln!(
                "[launcher] {} is not writable; keeping data in the OS local data folder instead",
                beside_exe.display()
            );
        }
    }
    if let Some(local) = dirs::data_local_dir() {
        let p = local.join("HBrowser").join(PORTABLE_DIR_NAME);
        if writable_dir(&p) {
            return Ok(p);
        }
    }
    let cwd = std::env::current_dir()?.join(PORTABLE_DIR_NAME);
    std::fs::create_dir_all(&cwd)?;
    Ok(cwd)
}

pub fn config_root() -> Result<PathBuf> {
    #[cfg(test)]
    let root = test_config_or_panic("config root");
    #[cfg(not(test))]
    let root = portable_root()?;
    std::fs::create_dir_all(&root)?;
    Ok(root)
}

/// What stays on this machine: in Portable Edition, stored alongside `config_root`.
pub fn local_root() -> Result<PathBuf> {
    #[cfg(test)]
    let root = test_config_or_panic("local root").join("local");
    #[cfg(not(test))]
    let root = portable_root()?;
    std::fs::create_dir_all(&root)?;
    Ok(root)
}

/// A test never reaches the owner's real folders: without a root of its own
/// it fails here, loudly, instead of writing into them.
#[cfg(test)]
pub(crate) fn test_config_or_panic(what: &str) -> PathBuf {
    if let Some(p) = TEST_CONFIG.with(|c| c.borrow().clone()) {
        return p;
    }
    let thread = std::thread::current();
    let msg = format!(
        "a test resolved the real {what} (thread {:?}): take crate::store::test_root(..) first",
        thread.name().unwrap_or("?")
    );
    // Straight to stderr, past the harness's capture, so a helper thread's panic shows too.
    use std::io::Write as _;
    let _ = writeln!(std::io::stderr(), "[store] {msg}");
    panic!("{msg}");
}

fn data_root_cell() -> &'static RwLock<Option<PathBuf>> {
    static CELL: OnceLock<RwLock<Option<PathBuf>>> = OnceLock::new();
    CELL.get_or_init(|| RwLock::new(None))
}

/// Point the heavy directories at `root` (None = back to the config dir).
pub fn set_data_root(root: Option<PathBuf>) {
    if let Ok(mut g) = data_root_cell().write() {
        *g = root;
    }
}

/// Where profiles, user-data, extensions and the trash live.
pub fn data_root() -> Result<PathBuf> {
    let over = data_root_cell().read().ok().and_then(|g| g.clone());
    match over {
        Some(p) => {
            std::fs::create_dir_all(&p)?;
            Ok(p)
        }
        None => config_root(),
    }
}

fn data_sub(name: &str) -> Result<PathBuf> {
    let p = data_root()?.join(name);
    std::fs::create_dir_all(&p)?;
    Ok(p)
}

pub fn profiles_dir() -> Result<PathBuf> {
    data_sub("profiles")
}

pub fn user_data_root() -> Result<PathBuf> {
    data_sub("user-data")
}

/// Where Chromium keeps the disk cache of the browser profile at `udd`. On macOS and Linux a
/// profile under the OS config folder gets it under the OS cache folder, at the same path.
pub fn browser_cache_twin(udd: &Path) -> Option<PathBuf> {
    #[cfg(any(target_os = "macos", target_os = "linux"))]
    if let (Some(config), Some(cache)) = (dirs::config_dir(), dirs::cache_dir()) {
        return udd.strip_prefix(&config).ok().map(|rel| cache.join(rel));
    }
    let _ = udd;
    None
}

/// Removes that cache with the profile: it is not inside the folder the profile is deleted with.
pub fn remove_browser_cache(udd: &Path) {
    if let Some(twin) = browser_cache_twin(udd) {
        let _ = std::fs::remove_dir_all(twin);
    }
}

/// Caches of profiles deleted before their cache went with them (#125). Returns how many.
pub fn sweep_orphan_caches() -> usize {
    let Ok(root) = user_data_root() else { return 0 };
    let Some(twin) = browser_cache_twin(&root) else { return 0 };
    let Ok(entries) = std::fs::read_dir(&twin) else { return 0 };
    let mut n = 0;
    for e in entries.flatten() {
        if e.path().is_dir() && !root.join(e.file_name()).exists() && std::fs::remove_dir_all(e.path()).is_ok() {
            n += 1;
        }
    }
    n
}

fn dir_size_bytes(path: &Path) -> u64 {
    let mut total: u64 = 0;
    let mut stack = vec![path.to_path_buf()];
    while let Some(dir) = stack.pop() {
        let Ok(entries) = std::fs::read_dir(&dir) else { continue };
        for e in entries.flatten() {
            let Ok(ft) = e.file_type() else { continue };
            if ft.is_symlink() {
                continue;
            }
            if ft.is_dir() {
                stack.push(e.path());
            } else if ft.is_file() {
                total = total.saturating_add(e.metadata().map_or(0, |m| m.len()));
            }
        }
    }
    total
}

fn remove_dir_if_over(path: &Path, threshold_bytes: u64) -> u64 {
    if !path.is_dir() {
        return 0;
    }
    let size = dir_size_bytes(path);
    if size >= threshold_bytes && std::fs::remove_dir_all(path).is_ok() {
        size
    } else {
        0
    }
}

/// Sites whose IndexedDB may be dropped when it grows past the limit: upload
/// pages that park whole videos there and rebuild it on the next visit.
const PRUNE_IDB_HOSTS: &[&str] = &["tiktok.com"];

/// Whether an IndexedDB folder name (`https_www.tiktok.com_0.indexeddb.blob`)
/// belongs to a host in `PRUNE_IDB_HOSTS` or one of its subdomains.
fn idb_origin_prunable(dir_name: &str) -> bool {
    let Some(origin) = dir_name.split(".indexeddb.").next() else { return false };
    // `<scheme>_<host>_<port>`: the host is between the first and the last `_`.
    let Some((_, rest)) = origin.split_once('_') else { return false };
    let host = rest.rsplit_once('_').map_or(rest, |(h, _)| h).to_ascii_lowercase();
    PRUNE_IDB_HOSTS
        .iter()
        .any(|h| host == *h || host.strip_suffix(h).is_some_and(|sub| sub.ends_with('.')))
}

/// Prune oversized media blobs (e.g. TikTok Studio upload IndexedDB caches),
/// bloated Chromium caches, and crash dumps from a *closed* profile `udd`,
/// while keeping Cookies, Local Storage, Session Storage, Preferences, Extensions
/// and every other site's IndexedDB intact.
pub fn prune_profile_bloat(udd: &Path) -> u64 {
    const MB: u64 = 1024 * 1024;
    if !udd.is_dir() || crate::reset::lock_is_live(udd) {
        return 0;
    }

    let mut freed: u64 = 0;

    // 1. Oversized IndexedDB media blobs (>= 32 MB), e.g. TikTok upload video caches.
    // Only for the sites listed in PRUNE_IDB_HOSTS: removing a database is
    // removing that site's data, and some sites keep their sign-in there
    // (WhatsApp Web, Telegram Web) or work offline from it.
    let idb_dir = udd.join("Default").join("IndexedDB");
    if let Ok(entries) = std::fs::read_dir(&idb_dir) {
        for e in entries.flatten() {
            let blob_dir = e.path();
            let name = e.file_name();
            let name_str = name.to_string_lossy();
            if blob_dir.is_dir() && name_str.ends_with(".indexeddb.blob") && idb_origin_prunable(&name_str) {
                let sz = dir_size_bytes(&blob_dir);
                if sz >= 32 * MB && std::fs::remove_dir_all(&blob_dir).is_ok() {
                    freed = freed.saturating_add(sz);
                    let prefix = &name_str[..name_str.len() - ".indexeddb.blob".len()];
                    let sibling = idb_dir.join(format!("{prefix}.indexeddb.leveldb"));
                    if sibling.is_dir() {
                        let lvl_sz = dir_size_bytes(&sibling);
                        if std::fs::remove_dir_all(&sibling).is_ok() {
                            freed = freed.saturating_add(lvl_sz);
                        }
                    }
                }
            }
        }
    }

    // 2. Oversized Chromium caches (thresholded so normal browsing stays warm).
    let cache_targets: &[(&[&str], u64)] = &[
        (&["Default", "Cache"], 200 * MB),
        (&["Default", "Code Cache"], 200 * MB),
        (&["Default", "Service Worker", "CacheStorage"], 150 * MB),
        (&["Default", "GPUCache"], 64 * MB),
        (&["Default", "DawnWebGPUCache"], 64 * MB),
        (&["GrShaderCache"], 64 * MB),
        (&["GraphiteDawnCache"], 64 * MB),
        (&["ShaderCache"], 64 * MB),
    ];
    for (parts, threshold) in cache_targets {
        let mut p = udd.to_path_buf();
        for part in *parts {
            p.push(part);
        }
        freed = freed.saturating_add(remove_dir_if_over(&p, *threshold));
    }

    // 3. Chromium crash dumps.
    let crash_dir = udd.join("Crashpad").join("reports");
    if let Ok(entries) = std::fs::read_dir(&crash_dir) {
        for e in entries.flatten() {
            let p = e.path();
            if p.is_file() && p.extension().is_some_and(|ext| ext.eq_ignore_ascii_case("dmp")) {
                let len = e.metadata().map_or(0, |m| m.len());
                if std::fs::remove_file(&p).is_ok() {
                    freed = freed.saturating_add(len);
                }
            }
        }
    }

    freed
}

/// Prune bloated caches and IndexedDB video blobs across all currently closed profiles.
pub fn prune_all_closed_profiles() -> (usize, u64) {
    let Ok(root) = user_data_root() else { return (0, 0) };
    let Ok(entries) = std::fs::read_dir(&root) else { return (0, 0) };
    let mut pruned = 0usize;
    let mut total_freed = 0u64;
    for e in entries.flatten() {
        let p = e.path();
        if p.is_dir() {
            let freed = prune_profile_bloat(&p);
            if freed > 0 {
                pruned += 1;
                total_freed = total_freed.saturating_add(freed);
            }
        }
    }
    (pruned, total_freed)
}

/// Unpacked extensions, one directory per id; `--load-extension` points here.
pub fn extensions_dir() -> Result<PathBuf> {
    data_sub("extensions")
}

/// Password-protected profiles' sealed browser data, one `<id>.data` each (#127).
pub fn protected_dir() -> Result<PathBuf> {
    data_sub("protected")
}

/// Deleted profiles, one `<id>.zip` + `<id>.json` manifest each.
pub fn trash_dir() -> Result<PathBuf> {
    data_sub("trash")
}

pub fn fingerprints_dir() -> Result<PathBuf> {
    let p = config_root()?.join("fingerprints");
    std::fs::create_dir_all(&p)?;
    Ok(p)
}

/// Cached Widevine CDM, seeded from a host Chrome install (or downloaded from
/// the project's git LFS bucket).  Every freshly-created profile gets a
/// pre-warmed copy so a DRM page doesn't stall on the component updater.
pub fn widevine_cache_dir() -> Result<PathBuf> {
    Ok(config_root()?.join("widevine-cdm"))
}

pub fn proxies_path() -> Result<PathBuf> {
    Ok(config_root()?.join("proxies.json"))
}

pub fn settings_path() -> Result<PathBuf> {
    Ok(config_root()?.join("settings.json"))
}

/// The proxy TLS one-way switch: `{"primary_distrusted", "min_generation"}`, only ever raised.
pub fn proxy_tls_sticky_path() -> Result<PathBuf> {
    Ok(config_root()?.join("proxy_tls_sticky.json"))
}

/// Folder-scoped bookmarks, merged into each profile's Bookmarks on launch.
pub fn bookmarks_path() -> Result<PathBuf> {
    Ok(config_root()?.join("bookmarks.json"))
}

/// Tags and which profiles carry them.
pub fn tags_path() -> Result<PathBuf> {
    Ok(config_root()?.join("tags.json"))
}

/// Profile templates: what a new profile starts with (#145).
pub fn templates_path() -> Result<PathBuf> {
    Ok(config_root()?.join("templates.json"))
}

/// Folders kept while empty, and each folder's color and icon.
pub fn folders_path() -> Result<PathBuf> {
    Ok(config_root()?.join("folders.json"))
}

/// Automation projects: one JSON file holding every project's blocks.
pub fn automation_path() -> Result<PathBuf> {
    Ok(config_root()?.join("automation.json"))
}

/// ProxyShard billing-API config (Bearer key). Kept in its own file so the
/// Settings page (which round-trips the whole Settings struct) can never
/// clobber the saved key.
/// What an OS leaves beside our files: macOS's "._name" twins on exFAT and FAT
/// drives, Finder and Explorer metadata. Never data, so every scan skips it.
pub fn is_os_litter(name: &std::ffi::OsStr) -> bool {
    let n = name.to_string_lossy();
    n.starts_with("._")
        || matches!(
            n.as_ref(),
            ".DS_Store" | ".Spotlight-V100" | ".Trashes" | ".fseventsd" | ".TemporaryItems" | "Thumbs.db" | "desktop.ini"
        )
}

pub fn psapi_path() -> Result<PathBuf> {
    Ok(config_root()?.join("psapi.json"))
}

/// A data root of a test's own, its config dir under it on this thread. Tests
/// that move the root take turns through this; all is undone on drop.
#[cfg(test)]
pub struct TestRoot {
    pub path: PathBuf,
    _turn: std::sync::MutexGuard<'static, ()>,
}

#[cfg(test)]
pub fn test_root(tag: &str) -> TestRoot {
    static TURN: std::sync::Mutex<()> = std::sync::Mutex::new(());
    let turn = TURN.lock().unwrap_or_else(|e| e.into_inner());
    let path = std::env::temp_dir().join(format!("shardx-{tag}-{}", uuid::Uuid::new_v4().simple()));
    std::fs::create_dir_all(&path).expect("make the test's data root");
    set_data_root(Some(path.clone()));
    TEST_CONFIG.with(|c| *c.borrow_mut() = Some(path.join("config")));
    TestRoot { path, _turn: turn }
}

#[cfg(test)]
thread_local! {
    /// The config dir of the test running on this thread, when it took one.
    static TEST_CONFIG: std::cell::RefCell<Option<PathBuf>> = const { std::cell::RefCell::new(None) };
}

/// Whether this thread's test keeps its settings under its own root.
#[cfg(test)]
pub fn test_config_set() -> bool {
    TEST_CONFIG.with(|c| c.borrow().is_some())
}

/// This thread's test config dir, for a child process of the test to use.
#[cfg(test)]
pub fn test_config() -> Option<PathBuf> {
    TEST_CONFIG.with(|c| c.borrow().clone())
}

/// A test's child process takes its parent's config dir, on this thread.
#[cfg(test)]
pub fn set_test_config(dir: Option<PathBuf>) {
    TEST_CONFIG.with(|c| *c.borrow_mut() = dir);
}

#[cfg(test)]
impl TestRoot {
    /// Settings-side files under the test's root; test_root does this already,
    /// so this only takes the config back after a test moved it elsewhere.
    pub fn with_config(self) -> Self {
        TEST_CONFIG.with(|c| *c.borrow_mut() = Some(self.path.join("config")));
        self
    }
}

#[cfg(test)]
impl Drop for TestRoot {
    fn drop(&mut self) {
        TEST_CONFIG.with(|c| *c.borrow_mut() = None);
        set_data_root(None);
        let _ = std::fs::remove_dir_all(&self.path);
    }
}

#[cfg(test)]
mod cache_twin_tests {
    use super::browser_cache_twin;

    /// #125: Chromium's own mapping, profile under the config folder -> same path under the cache one.
    #[cfg(any(target_os = "macos", target_os = "linux"))]
    #[test]
    fn a_profile_in_the_config_folder_has_its_cache_in_the_cache_folder() {
        let udd = dirs::config_dir().unwrap().join("shardx-launcher/user-data/abc");
        assert_eq!(browser_cache_twin(&udd), Some(dirs::cache_dir().unwrap().join("shardx-launcher/user-data/abc")));
    }

    #[test]
    fn a_profile_elsewhere_keeps_its_cache_inside() {
        assert_eq!(browser_cache_twin(std::path::Path::new("/Volumes/Data/shardx/user-data/abc")), None);
    }
}

#[cfg(test)]
mod prune_tests {
    use super::{idb_origin_prunable, prune_profile_bloat};

    #[test]
    fn only_listed_hosts_lose_their_indexeddb() {
        assert!(idb_origin_prunable("https_www.tiktok.com_0.indexeddb.blob"));
        assert!(idb_origin_prunable("https_tiktok.com_0.indexeddb.blob"));
        assert!(idb_origin_prunable("https_studio.TikTok.com_443.indexeddb.leveldb"));
        // Sign-ins and offline data of other sites stay.
        assert!(!idb_origin_prunable("https_web.whatsapp.com_0.indexeddb.blob"));
        assert!(!idb_origin_prunable("https_web.telegram.org_0.indexeddb.blob"));
        // A look-alike host is not a subdomain.
        assert!(!idb_origin_prunable("https_nottiktok.com_0.indexeddb.blob"));
        assert!(!idb_origin_prunable("https_tiktok.com.evil.net_0.indexeddb.blob"));
        assert!(!idb_origin_prunable("garbage"));
    }

    #[test]
    fn a_large_other_site_database_is_kept() {
        let dir = std::env::temp_dir().join(format!("hb-prune-{}", uuid::Uuid::new_v4().simple()));
        let idb = dir.join("Default").join("IndexedDB");
        let keep = idb.join("https_web.whatsapp.com_0.indexeddb.blob");
        let drop = idb.join("https_www.tiktok.com_0.indexeddb.blob");
        let drop_db = idb.join("https_www.tiktok.com_0.indexeddb.leveldb");
        for d in [&keep, &drop, &drop_db] {
            std::fs::create_dir_all(d).unwrap();
        }
        let big = vec![0u8; 33 * 1024 * 1024];
        std::fs::write(keep.join("1"), &big).unwrap();
        std::fs::write(drop.join("1"), &big).unwrap();
        std::fs::write(drop_db.join("CURRENT"), b"x").unwrap();

        let freed = prune_profile_bloat(&dir);
        assert!(freed >= big.len() as u64, "the TikTok blob went: {freed}");
        assert!(!drop.exists() && !drop_db.exists(), "the TikTok database went with its blobs");
        assert!(keep.join("1").exists(), "another site's database stays");
        let _ = std::fs::remove_dir_all(&dir);
    }
}

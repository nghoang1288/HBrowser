//! Hvideo Outbox scanner, Niche/Platform profile mapping, and Hybrid Patchright+Motion runner.

use anyhow::{Context, Result};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, OnceLock};
use tauri::{AppHandle, Emitter};
use tokio::io::{AsyncBufReadExt, BufReader};
use tokio::process::Command;

const DEFAULT_OUTBOX_DIR: &str = r"D:\Hvideo-Portable\workspace\outbox";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct NichePreset {
    pub id: String,
    pub name: String,
    #[serde(default)]
    pub default_profile_id: Option<String>,
    #[serde(default)]
    pub platform_profiles: HashMap<String, String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct PublisherConfig {
    #[serde(default = "default_outbox_dir")]
    pub outbox_dir: String,
    #[serde(default)]
    pub default_profile_id: Option<String>,
    #[serde(default)]
    pub platform_profiles: HashMap<String, String>,
    #[serde(default)]
    pub niche_presets: Vec<NichePreset>,
    #[serde(default = "default_mode")]
    pub default_mode: String,
    #[serde(default)]
    pub page_dir: String,
    #[serde(default)]
    pub youtube_channel_id: String,
    #[serde(default)]
    pub facebook_page_id: String,
    #[serde(default)]
    pub facebook_page_name: String,
    #[serde(default)]
    pub instagram_handle: String,
    #[serde(default)]
    pub threads_handle: String,
    #[serde(default = "default_batch_delay")]
    pub batch_delay_sec: u64,
}

fn default_outbox_dir() -> String {
    DEFAULT_OUTBOX_DIR.to_string()
}

fn default_mode() -> String {
    "preview".to_string()
}

fn default_batch_delay() -> u64 {
    4
}

fn default_sound_db() -> f64 {
    -18.0
}

fn default_yt_visibility() -> String {
    "public".to_string()
}

impl Default for PublisherConfig {
    fn default() -> Self {
        Self {
            outbox_dir: default_outbox_dir(),
            default_profile_id: None,
            platform_profiles: HashMap::new(),
            niche_presets: Vec::new(),
            default_mode: default_mode(),
            page_dir: String::new(),
            youtube_channel_id: String::new(),
            facebook_page_id: String::new(),
            facebook_page_name: String::new(),
            instagram_handle: String::new(),
            threads_handle: String::new(),
            batch_delay_sec: default_batch_delay(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct PublishRecord {
    pub project_folder: String,
    pub platform: String,
    pub status: String,
    pub mode: String,
    pub profile_id: String,
    pub updated_at_ms: u64,
    pub message: String,
    #[serde(default)]
    pub screenshot_path: String,
    #[serde(default)]
    pub scheduled_at: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct PublisherHistory {
    #[serde(default)]
    pub records: HashMap<String, HashMap<String, PublishRecord>>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct OutboxProjectItem {
    pub folder_name: String,
    pub project_dir: String,
    pub manifest_path: String,
    pub project_id: Option<i64>,
    pub exported_at: String,
    pub title: String,
    pub description: String,
    pub hashtags: Vec<String>,
    pub full_caption: String,
    pub hook_text: String,
    pub recap_text: String,
    pub thumbnail_hook: String,
    pub target_platforms: Vec<String>,
    pub scheduled_at: String,
    pub publish_now: bool,
    pub video_path: String,
    pub video_exists: bool,
    pub thumbnail_path: String,
    pub thumbnail_exists: bool,
    pub srt_path: String,
    pub caption_path: String,
    pub source_url: String,
    pub qa_score: Option<i64>,
    pub qa_verdict: String,
    #[serde(default)]
    pub credit: String,
    #[serde(default)]
    pub tiktok_sound: String,
    #[serde(default)]
    pub tiktok_sound_match: String,
    #[serde(default = "default_sound_db")]
    pub tiktok_sound_db: f64,
    #[serde(default = "default_yt_visibility")]
    pub youtube_visibility: String,
    #[serde(default)]
    pub youtube_channel_id: String,
    #[serde(default)]
    pub facebook_page_id: String,
    #[serde(default)]
    pub facebook_page_name: String,
    #[serde(default)]
    pub instagram_handle: String,
    #[serde(default)]
    pub threads_handle: String,
    #[serde(default)]
    pub niche_id: String,
    #[serde(default)]
    pub scout_campaign_id: String,
    #[serde(default)]
    pub scout_candidate_id: String,
    #[serde(default)]
    pub auto_schedule: bool,
    pub history: HashMap<String, PublishRecord>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct RunPublishRequest {
    pub project_dir: String,
    pub folder_name: String,
    pub platforms: Vec<String>,
    pub mode: String,
    #[serde(default)]
    pub schedule: Option<String>,
    #[serde(default)]
    pub publish_now: bool,
    #[serde(default)]
    pub profile_overrides: HashMap<String, String>,
    #[serde(default)]
    pub tiktok_sound: Option<String>,
    #[serde(default)]
    pub tiktok_sound_match: Option<String>,
    #[serde(default)]
    pub tiktok_sound_db: Option<f64>,
    #[serde(default)]
    pub youtube_visibility: Option<String>,
    #[serde(default)]
    pub youtube_channel_id: Option<String>,
    #[serde(default)]
    pub facebook_page_id: Option<String>,
    #[serde(default)]
    pub facebook_page_name: Option<String>,
    #[serde(default)]
    pub instagram_handle: Option<String>,
    #[serde(default)]
    pub threads_handle: Option<String>,
    #[serde(default)]
    pub hook_text: Option<String>,
    #[serde(default)]
    pub credit: Option<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct StudioInspectResult {
    pub platform: String,
    pub blocked: bool,
    pub message: String,
    pub url: String,
    pub channel_id: String,
    pub shorts_count: Option<u64>,
    pub screenshot: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct PublisherEventPayload {
    pub kind: String,
    pub folder_name: String,
    pub platform: String,
    pub status: String,
    pub message: String,
    pub screenshot: String,
}

static CANCEL_FLAG: AtomicBool = AtomicBool::new(false);

fn active_pid_cell() -> &'static Mutex<Option<u32>> {
    static CELL: OnceLock<Mutex<Option<u32>>> = OnceLock::new();
    CELL.get_or_init(|| Mutex::new(None))
}

fn active_publish_profiles() -> &'static Mutex<HashSet<String>> {
    static CELL: OnceLock<Mutex<HashSet<String>>> = OnceLock::new();
    CELL.get_or_init(|| Mutex::new(HashSet::new()))
}

struct PublishProfileGuard(String);

impl PublishProfileGuard {
    fn acquire(profile_id: &str) -> Self {
        if let Ok(mut s) = active_publish_profiles().lock() {
            s.insert(profile_id.to_string());
        }
        Self(profile_id.to_string())
    }
}

impl Drop for PublishProfileGuard {
    fn drop(&mut self) {
        if let Ok(mut s) = active_publish_profiles().lock() {
            s.remove(&self.0);
        }
    }
}

pub(crate) fn unix_ms() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

pub(crate) fn publisher_dir() -> Result<PathBuf> {
    let dir = crate::store::config_root()?.join("publisher");
    fs::create_dir_all(&dir)?;
    Ok(dir)
}

fn config_path() -> Result<PathBuf> {
    Ok(publisher_dir()?.join("config.json"))
}

pub(crate) fn history_path() -> Result<PathBuf> {
    Ok(publisher_dir()?.join("history.json"))
}

pub(crate) fn screenshots_dir() -> Result<PathBuf> {
    let dir = publisher_dir()?.join("screenshots");
    fs::create_dir_all(&dir)?;
    Ok(dir)
}

pub(crate) fn load_config_inner() -> Result<PublisherConfig> {
    let path = config_path()?;
    if !path.is_file() {
        return Ok(PublisherConfig::default());
    }
    let body = fs::read_to_string(&path)?;
    Ok(serde_json::from_str(&body).unwrap_or_default())
}

fn save_config_inner(cfg: &PublisherConfig) -> Result<()> {
    let path = config_path()?;
    fs::write(&path, serde_json::to_string_pretty(cfg)?)?;
    Ok(())
}

fn load_history_inner() -> PublisherHistory {
    let Ok(path) = history_path() else {
        return PublisherHistory::default();
    };
    if !path.is_file() {
        return PublisherHistory::default();
    }
    fs::read_to_string(&path)
        .ok()
        .and_then(|s| serde_json::from_str(&s).ok())
        .unwrap_or_default()
}

fn save_history_record(rec: &PublishRecord) -> Result<()> {
    let mut hist = load_history_inner();
    let per_proj = hist.records.entry(rec.project_folder.clone()).or_default();
    per_proj.insert(rec.platform.clone(), rec.clone());
    let path = history_path()?;
    fs::write(&path, serde_json::to_string_pretty(&hist)?)?;
    Ok(())
}

/// Locate `publisher-engine/cli.py` alongside the portable exe or inside the workspace.
pub(crate) fn resolve_engine_cli() -> Result<PathBuf> {
    if let Ok(p) = std::env::var("SHARDBROWSER_PUBLISHER_ENGINE") {
        let pb = PathBuf::from(p.trim());
        if pb.is_file() {
            return Ok(pb);
        }
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            for ancestor in dir.ancestors() {
                let cand = ancestor.join("publisher-engine").join("cli.py");
                if cand.is_file() {
                    return Ok(cand);
                }
            }
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        for ancestor in cwd.ancestors() {
            let cand = ancestor.join("publisher-engine").join("cli.py");
            if cand.is_file() {
                return Ok(cand);
            }
        }
    }
    anyhow::bail!("Không tìm thấy publisher-engine/cli.py trong thư mục ứng dụng hoặc workspace.")
}

pub(crate) fn resolve_python_bin(cli_path: &Path) -> String {
    if let Ok(p) = std::env::var("SHARDBROWSER_PYTHON") {
        let trimmed = p.trim();
        if !trimmed.is_empty() && Path::new(trimmed).is_file() {
            return trimmed.to_string();
        }
    }
    if let Some(root) = cli_path.parent().and_then(|p| p.parent()) {
        for rel in ["python/python.exe", ".venv/Scripts/python.exe", "venv/Scripts/python.exe"] {
            let cand = root.join(rel);
            if cand.is_file() {
                return cand.to_string_lossy().into_owned();
            }
        }
    }
    "python".to_string()
}

fn resolve_asset_path(project_dir: &Path, declared: Option<&str>, fallbacks: &[&str]) -> (String, bool) {
    for name in fallbacks {
        let cand = project_dir.join(name);
        if cand.is_file() {
            return (cand.to_string_lossy().into_owned(), true);
        }
    }
    if let Some(raw) = declared.filter(|s| !s.trim().is_empty()) {
        let p = Path::new(raw);
        if p.is_file() {
            return (p.to_string_lossy().into_owned(), true);
        }
        if let Some(fname) = p.file_name() {
            let sibling = project_dir.join(fname);
            if sibling.is_file() {
                return (sibling.to_string_lossy().into_owned(), true);
            }
        }
        return (raw.to_string(), false);
    }
    (String::new(), false)
}

fn json_str(v: &Value, key: &str) -> String {
    v.get(key)
        .and_then(|x| x.as_str())
        .unwrap_or("")
        .trim()
        .to_string()
}

fn parse_outbox_project(project_dir: &Path, history: &PublisherHistory) -> Result<OutboxProjectItem> {
    let manifest_path = project_dir.join("publish_manifest.json");
    let raw_text = fs::read_to_string(&manifest_path)
        .with_context(|| format!("Đọc {}", manifest_path.display()))?;
    let v: Value = serde_json::from_str(&raw_text)
        .with_context(|| format!("Parse JSON {}", manifest_path.display()))?;

    let folder_name = project_dir
        .file_name()
        .map(|n| n.to_string_lossy().into_owned())
        .unwrap_or_default();

    let (video_path, video_exists) = resolve_asset_path(
        project_dir,
        v.get("video_path").and_then(|x| x.as_str()),
        &["video.mp4", "output.mp4"],
    );
    let (thumbnail_path, thumbnail_exists) = resolve_asset_path(
        project_dir,
        v.get("thumbnail_path").and_then(|x| x.as_str()),
        &["thumbnail.jpg", "thumbnail.png"],
    );
    let (srt_path, _) = resolve_asset_path(
        project_dir,
        v.get("srt_path").and_then(|x| x.as_str()),
        &["subtitles.srt"],
    );
    let (caption_path, _) = resolve_asset_path(
        project_dir,
        v.get("caption_path").and_then(|x| x.as_str()),
        &["caption.txt"],
    );

    let title = json_str(&v, "title");
    let description = json_str(&v, "description");
    let hashtags: Vec<String> = v
        .get("hashtags")
        .and_then(|x| x.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|s| s.as_str().map(|t| t.trim().to_string()))
                .filter(|t| !t.is_empty())
                .collect()
        })
        .unwrap_or_default();

    let mut full_caption = json_str(&v, "full_caption");
    if full_caption.is_empty() && !caption_path.is_empty() {
        if let Ok(txt) = fs::read_to_string(&caption_path) {
            full_caption = txt.trim().to_string();
        }
    }
    if full_caption.is_empty() {
        let mut parts = Vec::new();
        if !title.is_empty() {
            parts.push(title.clone());
        }
        if !description.is_empty() {
            parts.push(description.clone());
        }
        if !hashtags.is_empty() {
            parts.push(hashtags.join(" "));
        }
        full_caption = parts.join("\n\n");
    }

    let target_platforms: Vec<String> = v
        .get("target_platforms")
        .and_then(|x| x.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|s| s.as_str().map(|t| t.trim().to_ascii_lowercase()))
                .filter(|t| !t.is_empty())
                .collect()
        })
        .unwrap_or_else(|| vec!["tiktok".into(), "youtube".into(), "facebook".into()]);

    let proj_history = history.records.get(&folder_name).cloned().unwrap_or_default();

    let tiktok_sound = {
        let s = json_str(&v, "tiktok_sound");
        if s.is_empty() { json_str(&v, "sound") } else { s }
    };
    let tiktok_sound_match = {
        let s = json_str(&v, "tiktok_sound_match");
        if s.is_empty() { json_str(&v, "sound_match") } else { s }
    };
    let tiktok_sound_db = v
        .get("tiktok_sound_db")
        .or_else(|| v.get("sound_db"))
        .and_then(|x| x.as_f64())
        .unwrap_or(-18.0);
    let youtube_visibility = {
        let s = json_str(&v, "youtube_visibility");
        let s = if s.is_empty() { json_str(&v, "visibility") } else { s };
        if s.is_empty() { "public".to_string() } else { s.to_ascii_lowercase() }
    };
    let youtube_channel_id = {
        let s = json_str(&v, "youtube_channel_id");
        if s.is_empty() { json_str(&v, "channel_id") } else { s }
    };
    let facebook_page_id = {
        let s = json_str(&v, "facebook_page_id");
        if s.is_empty() { json_str(&v, "page_id") } else { s }
    };
    let facebook_page_name = {
        let s = json_str(&v, "facebook_page_name");
        if s.is_empty() { json_str(&v, "page_name") } else { s }
    };
    let instagram_handle = {
        let s = json_str(&v, "instagram_handle");
        let raw = if s.is_empty() { json_str(&v, "ig_handle") } else { s };
        raw.trim_start_matches('@').to_string()
    };
    let threads_handle = {
        let s = json_str(&v, "threads_handle");
        let raw = if s.is_empty() { json_str(&v, "handle") } else { s };
        raw.trim_start_matches('@').to_string()
    };

    Ok(OutboxProjectItem {
        folder_name,
        project_dir: project_dir.to_string_lossy().into_owned(),
        manifest_path: manifest_path.to_string_lossy().into_owned(),
        project_id: v.get("project_id").and_then(|x| x.as_i64()),
        exported_at: json_str(&v, "exported_at"),
        title,
        description,
        hashtags,
        full_caption,
        hook_text: json_str(&v, "hook_text"),
        recap_text: json_str(&v, "recap_text"),
        thumbnail_hook: json_str(&v, "thumbnail_hook"),
        target_platforms,
        scheduled_at: json_str(&v, "scheduled_at"),
        publish_now: v.get("publish_now").and_then(|x| x.as_bool()).unwrap_or(true),
        video_path,
        video_exists,
        thumbnail_path,
        thumbnail_exists,
        srt_path,
        caption_path,
        source_url: json_str(&v, "source_url"),
        qa_score: v.get("qa_score").and_then(|x| x.as_i64()),
        qa_verdict: json_str(&v, "qa_verdict"),
        credit: json_str(&v, "credit"),
        tiktok_sound,
        tiktok_sound_match,
        tiktok_sound_db,
        youtube_visibility,
        youtube_channel_id,
        facebook_page_id,
        facebook_page_name,
        instagram_handle,
        threads_handle,
        niche_id: json_str(&v, "niche_id"),
        scout_campaign_id: json_str(&v, "scout_campaign_id"),
        scout_candidate_id: json_str(&v, "scout_candidate_id"),
        auto_schedule: v.get("auto_schedule").and_then(|x| x.as_bool()).unwrap_or(false),
        history: proj_history,
    })
}

pub(crate) async fn ensure_profile_cdp_opts(profile_id: &str, start_minimized: bool) -> Result<String> {
    let tracker = crate::process::Tracker::shared();
    if tracker.is_running(profile_id) {
        if let Some(cdp) = tracker.cdp(profile_id) {
            if start_minimized {
                if let Some(os_pid) = tracker.pid_of(profile_id) {
                    crate::process::minimize_windows(os_pid);
                }
            }
            return Ok(cdp.web_socket_debugger_url);
        }
        let _ = tracker.kill(profile_id).await;
        let deadline = std::time::Instant::now() + std::time::Duration::from_secs(12);
        while std::time::Instant::now() < deadline {
            if !tracker.is_running(profile_id) {
                break;
            }
            tokio::time::sleep(std::time::Duration::from_millis(300)).await;
        }
        if tracker.is_running(profile_id) {
            anyhow::bail!("Không thể đóng profile '{profile_id}' đang chạy để bật CDP.");
        }
    }
    let b = crate::bus().await.map_err(|e| anyhow::anyhow!(e))?;
    let outcome = if start_minimized {
        crate::launch::launch_profile_minimized(profile_id, true, b.port, &b.token).await?
    } else {
        crate::launch::launch_profile_unlocked(
            profile_id,
            true,
            crate::launch::Look::default(),
            b.port,
            &b.token,
            None,
            crate::launch::ProxyTls::Unattended,
        )
        .await?
    };
    if start_minimized && outcome.pid > 0 {
        crate::process::minimize_windows(outcome.pid);
    }
    if let Some(cdp) = outcome.cdp {
        return Ok(cdp.web_socket_debugger_url);
    }
    if let Some(cdp) = tracker.cdp(profile_id) {
        return Ok(cdp.web_socket_debugger_url);
    }
    anyhow::bail!(
        "{}",
        outcome
            .cdp_error
            .unwrap_or_else(|| format!("Profile '{profile_id}' đã khởi chạy nhưng chưa có cổng CDP."))
    )
}

async fn ensure_profile_cdp(profile_id: &str) -> Result<String> {
    ensure_profile_cdp_opts(profile_id, false).await
}

pub(crate) fn spawn_python_cmd(python_bin: &str, args: &[String]) -> Result<tokio::process::Child> {
    let mut cmd = Command::new(python_bin);
    cmd.args(args)
        .env("PYTHONUNBUFFERED", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(windows)]
    {
        // CREATE_NO_WINDOW prevents flashing console windows when running sidecar worker.
        cmd.creation_flags(0x0800_0000);
    }
    cmd.spawn().with_context(|| format!("Khởi chạy {python_bin}"))
}

fn emit(app: &AppHandle, payload: PublisherEventPayload) {
    let _ = app.emit("publisher:event", payload);
}

#[tauri::command]
pub fn publisher_get_config() -> Result<PublisherConfig, String> {
    load_config_inner().map_err(|e| e.to_string())
}

#[tauri::command]
pub fn publisher_save_config(config: PublisherConfig) -> Result<PublisherConfig, String> {
    save_config_inner(&config).map_err(|e| e.to_string())?;
    Ok(config)
}

#[tauri::command]
pub fn publisher_scan_outbox() -> Result<Vec<OutboxProjectItem>, String> {
    let cfg = load_config_inner().map_err(|e| e.to_string())?;
    let root = PathBuf::from(cfg.outbox_dir.trim());
    if !root.is_dir() {
        return Ok(Vec::new());
    }
    let history = load_history_inner();
    let entries = fs::read_dir(&root).map_err(|e| e.to_string())?;
    let mut items = Vec::new();
    for entry in entries.flatten() {
        let path = entry.path();
        if path.is_dir() && path.join("publish_manifest.json").is_file() {
            if let Ok(item) = parse_outbox_project(&path, &history) {
                items.push(item);
            }
        }
    }
    items.sort_by(|a, b| {
        let a_id = a.project_id.unwrap_or(-1);
        let b_id = b.project_id.unwrap_or(-1);
        b_id.cmp(&a_id).then_with(|| b.folder_name.cmp(&a.folder_name))
    });
    Ok(items)
}

#[derive(Debug, Clone, Deserialize)]
pub struct ManifestUpdatePayload {
    pub title: String,
    pub full_caption: String,
    pub hashtags: Vec<String>,
    pub target_platforms: Vec<String>,
    pub scheduled_at: String,
    pub publish_now: bool,
    #[serde(default)]
    pub hook_text: String,
    #[serde(default)]
    pub credit: String,
    #[serde(default)]
    pub tiktok_sound: String,
    #[serde(default)]
    pub tiktok_sound_match: String,
    #[serde(default = "default_sound_db")]
    pub tiktok_sound_db: f64,
    #[serde(default = "default_yt_visibility")]
    pub youtube_visibility: String,
    #[serde(default)]
    pub youtube_channel_id: String,
    #[serde(default)]
    pub facebook_page_id: String,
    #[serde(default)]
    pub facebook_page_name: String,
    #[serde(default)]
    pub instagram_handle: String,
    #[serde(default)]
    pub threads_handle: String,
}

#[tauri::command]
pub fn publisher_save_manifest(project_dir: String, patch: ManifestUpdatePayload) -> Result<(), String> {
    let pdir = PathBuf::from(&project_dir);
    let manifest_path = pdir.join("publish_manifest.json");
    if !manifest_path.is_file() {
        return Err(format!("Không tìm thấy {}", manifest_path.display()));
    }
    let raw = fs::read_to_string(&manifest_path).map_err(|e| e.to_string())?;
    let mut val: Value = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
    if let Some(obj) = val.as_object_mut() {
        obj.insert("title".into(), Value::String(patch.title));
        obj.insert("full_caption".into(), Value::String(patch.full_caption.clone()));
        obj.insert(
            "hashtags".into(),
            Value::Array(patch.hashtags.into_iter().map(Value::String).collect()),
        );
        obj.insert(
            "target_platforms".into(),
            Value::Array(patch.target_platforms.into_iter().map(Value::String).collect()),
        );
        obj.insert("scheduled_at".into(), Value::String(patch.scheduled_at));
        obj.insert("publish_now".into(), Value::Bool(patch.publish_now));
        obj.insert("hook_text".into(), Value::String(patch.hook_text));
        obj.insert("credit".into(), Value::String(patch.credit));
        obj.insert("tiktok_sound".into(), Value::String(patch.tiktok_sound));
        obj.insert("tiktok_sound_match".into(), Value::String(patch.tiktok_sound_match));
        obj.insert("tiktok_sound_db".into(), Value::from(patch.tiktok_sound_db));
        obj.insert("youtube_visibility".into(), Value::String(patch.youtube_visibility));
        obj.insert("youtube_channel_id".into(), Value::String(patch.youtube_channel_id));
        obj.insert("facebook_page_id".into(), Value::String(patch.facebook_page_id));
        obj.insert("facebook_page_name".into(), Value::String(patch.facebook_page_name));
        obj.insert(
            "instagram_handle".into(),
            Value::String(patch.instagram_handle.trim().trim_start_matches('@').to_string()),
        );
        obj.insert(
            "threads_handle".into(),
            Value::String(patch.threads_handle.trim().trim_start_matches('@').to_string()),
        );
    }
    fs::write(&manifest_path, serde_json::to_string_pretty(&val).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;
    let caption_path = pdir.join("caption.txt");
    let _ = fs::write(&caption_path, patch.full_caption);
    Ok(())
}

#[tauri::command]
pub fn publisher_read_screenshot(path: String) -> Result<String, String> {
    use base64::Engine as _;
    let p = PathBuf::from(path.trim());
    if !p.is_file() {
        return Err("Không tìm thấy ảnh chụp màn hình.".into());
    }
    let bytes = fs::read(&p).map_err(|e| e.to_string())?;
    let b64 = base64::engine::general_purpose::STANDARD.encode(&bytes);
    Ok(format!("data:image/png;base64,{b64}"))
}

#[tauri::command]
pub async fn publisher_open_studio(profile_id: String, platform: String) -> Result<String, String> {
    let cdp_url = ensure_profile_cdp(&profile_id)
        .await
        .map_err(|e| e.to_string())?;
    let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
    let py_bin = resolve_python_bin(&cli_path);
    let args = vec![
        "-u".to_string(),
        cli_path.to_string_lossy().into_owned(),
        "open-studio".to_string(),
        "--cdp-url".to_string(),
        cdp_url,
        "--platform".to_string(),
        platform.to_ascii_lowercase(),
    ];
    let child = spawn_python_cmd(&py_bin, &args).map_err(|e| e.to_string())?;
    let output = child.wait_with_output().await.map_err(|e| e.to_string())?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!("Không mở được Studio ({platform}): {stderr}"));
    }
    Ok(format!("Đã mở Studio {platform}"))
}

fn resolve_setting<'a>(explicit: Option<&'a str>, fallback: &'a str) -> Option<&'a str> {
    explicit
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .or_else(|| {
            let f = fallback.trim();
            (!f.is_empty()).then_some(f)
        })
}

#[tauri::command]
pub async fn publisher_inspect_studio(
    profile_id: String,
    platform: String,
    channel_id: Option<String>,
    page_name: Option<String>,
    ig_handle: Option<String>,
    threads_handle: Option<String>,
) -> Result<StudioInspectResult, String> {
    let cfg = load_config_inner().unwrap_or_default();
    let cdp_url = ensure_profile_cdp(&profile_id)
        .await
        .map_err(|e| e.to_string())?;
    let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
    let py_bin = resolve_python_bin(&cli_path);
    let shot_dir = screenshots_dir().map_err(|e| e.to_string())?;
    let plat_low = platform.trim().to_ascii_lowercase();

    let mut args = vec![
        "-u".to_string(),
        cli_path.to_string_lossy().into_owned(),
        "inspect".to_string(),
        "--cdp-url".to_string(),
        cdp_url,
        "--platform".to_string(),
        plat_low.clone(),
        "--screenshot-dir".to_string(),
        shot_dir.to_string_lossy().into_owned(),
    ];
    match plat_low.as_str() {
        "facebook" => {
            if let Some(pid) = resolve_setting(channel_id.as_deref(), &cfg.facebook_page_id) {
                args.push("--fb-page-id".to_string());
                args.push(pid.to_string());
            }
            if let Some(pname) = resolve_setting(page_name.as_deref(), &cfg.facebook_page_name) {
                args.push("--fb-page-name".to_string());
                args.push(pname.to_string());
            }
        }
        "instagram" => {
            if let Some(pid) = resolve_setting(channel_id.as_deref(), &cfg.facebook_page_id) {
                args.push("--fb-page-id".to_string());
                args.push(pid.to_string());
            }
            if let Some(ig) = resolve_setting(ig_handle.as_deref(), &cfg.instagram_handle) {
                args.push("--ig-handle".to_string());
                args.push(ig.trim_start_matches('@').to_string());
            }
        }
        "threads" => {
            let th = resolve_setting(threads_handle.as_deref(), "")
                .or_else(|| resolve_setting(channel_id.as_deref(), &cfg.threads_handle));
            if let Some(handle) = th {
                args.push("--threads-handle".to_string());
                args.push(handle.trim_start_matches('@').to_string());
            }
        }
        _ => {
            if let Some(ch) = resolve_setting(channel_id.as_deref(), &cfg.youtube_channel_id) {
                args.push("--channel-id".to_string());
                args.push(ch.to_string());
            }
        }
    }

    let child = spawn_python_cmd(&py_bin, &args).map_err(|e| e.to_string())?;
    let output = child.wait_with_output().await.map_err(|e| e.to_string())?;
    let stdout = String::from_utf8_lossy(&output.stdout);
    let stderr = String::from_utf8_lossy(&output.stderr);

    for line in stdout.lines().rev() {
        if let Ok(ev) = serde_json::from_str::<Value>(line) {
            if ev.get("type").and_then(|v| v.as_str()) == Some("inspect") {
                return Ok(StudioInspectResult {
                    platform: ev.get("platform").and_then(|v| v.as_str()).unwrap_or(&plat_low).to_string(),
                    blocked: ev.get("blocked").and_then(|v| v.as_bool()).unwrap_or(false),
                    message: ev.get("message").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                    url: ev.get("url").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                    channel_id: ev.get("channel_id").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                    shorts_count: ev.get("shorts_count").and_then(|v| v.as_u64()),
                    screenshot: ev.get("screenshot").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                });
            }
        }
    }

    Err(format!(
        "Không kiểm tra được Studio ({plat_low}): {}",
        if !stderr.trim().is_empty() { stderr.trim() } else { stdout.trim() }
    ))
}

#[tauri::command]
pub fn publisher_cancel_job() -> Result<(), String> {
    CANCEL_FLAG.store(true, Ordering::SeqCst);
    if let Ok(mut guard) = active_pid_cell().lock() {
        if let Some(pid) = guard.take() {
            kill_pid_tree(pid);
        }
    }
    Ok(())
}

#[tauri::command]
pub async fn publisher_run_job(app: AppHandle, req: RunPublishRequest) -> Result<Vec<PublishRecord>, String> {
    CANCEL_FLAG.store(false, Ordering::SeqCst);
    let cfg = load_config_inner().map_err(|e| e.to_string())?;
    let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
    let py_bin = resolve_python_bin(&cli_path);
    let shot_dir = screenshots_dir().map_err(|e| e.to_string())?;
    let manifest_path = PathBuf::from(&req.project_dir).join("publish_manifest.json");
    if !manifest_path.is_file() {
        return Err(format!("Không tìm thấy manifest tại {}", manifest_path.display()));
    }

    let mut results = Vec::new();

    for raw_platform in &req.platforms {
        if CANCEL_FLAG.load(Ordering::SeqCst) {
            break;
        }
        let platform = raw_platform.trim().to_ascii_lowercase();
        let profile_id = req
            .profile_overrides
            .get(&platform)
            .cloned()
            .filter(|s| !s.trim().is_empty())
            .or_else(|| cfg.platform_profiles.get(&platform).cloned().filter(|s| !s.trim().is_empty()))
            .or_else(|| cfg.default_profile_id.clone().filter(|s| !s.trim().is_empty()));

        let Some(profile_id) = profile_id else {
            let rec = PublishRecord {
                project_folder: req.folder_name.clone(),
                platform: platform.clone(),
                status: "failed".into(),
                mode: req.mode.clone(),
                profile_id: String::new(),
                updated_at_ms: unix_ms(),
                message: format!("Chưa gán Profile trình duyệt cho nền tảng {platform}."),
                screenshot_path: String::new(),
                scheduled_at: req.schedule.clone().unwrap_or_default(),
            };
            let _ = save_history_record(&rec);
            emit(
                &app,
                PublisherEventPayload {
                    kind: "result".into(),
                    folder_name: req.folder_name.clone(),
                    platform: platform.clone(),
                    status: rec.status.clone(),
                    message: rec.message.clone(),
                    screenshot: String::new(),
                },
            );
            results.push(rec);
            continue;
        };

        emit(
            &app,
            PublisherEventPayload {
                kind: "status".into(),
                folder_name: req.folder_name.clone(),
                platform: platform.clone(),
                status: "running".into(),
                message: format!("Đang mở/kết nối CDP tới profile {profile_id}..."),
                screenshot: String::new(),
            },
        );

        let _pub_prof_guard = PublishProfileGuard::acquire(&profile_id);
        let cdp_url = match ensure_profile_cdp(&profile_id).await {
            Ok(ws) => ws,
            Err(e) => {
                let rec = PublishRecord {
                    project_folder: req.folder_name.clone(),
                    platform: platform.clone(),
                    status: "failed".into(),
                    mode: req.mode.clone(),
                    profile_id: profile_id.clone(),
                    updated_at_ms: unix_ms(),
                    message: format!("Lỗi khởi chạy CDP profile: {e}"),
                    screenshot_path: String::new(),
                    scheduled_at: req.schedule.clone().unwrap_or_default(),
                };
                let _ = save_history_record(&rec);
                emit(
                    &app,
                    PublisherEventPayload {
                        kind: "result".into(),
                        folder_name: req.folder_name.clone(),
                        platform: platform.clone(),
                        status: rec.status.clone(),
                        message: rec.message.clone(),
                        screenshot: String::new(),
                    },
                );
                results.push(rec);
                continue;
            }
        };

        let mut args = vec![
            "-u".to_string(),
            cli_path.to_string_lossy().into_owned(),
            "run".to_string(),
            "--cdp-url".to_string(),
            cdp_url,
            "--platform".to_string(),
            platform.clone(),
            "--manifest".to_string(),
            manifest_path.to_string_lossy().into_owned(),
            "--mode".to_string(),
            req.mode.clone(),
            "--screenshot-dir".to_string(),
            shot_dir.to_string_lossy().into_owned(),
        ];
        if req.publish_now {
            args.push("--publish-now".to_string());
        } else if let Some(sched) = req.schedule.as_ref().filter(|s| !s.trim().is_empty()) {
            args.push("--schedule".to_string());
            args.push(sched.trim().to_string());
        }
        if let Some(s) = req.tiktok_sound.as_ref().map(|x| x.trim()).filter(|x| !x.is_empty()) {
            args.push("--sound".to_string());
            args.push(s.to_string());
        }
        if let Some(m) = req.tiktok_sound_match.as_ref().map(|x| x.trim()).filter(|x| !x.is_empty()) {
            args.push("--sound-match".to_string());
            args.push(m.to_string());
        }
        if let Some(db) = req.tiktok_sound_db {
            args.push("--sound-db".to_string());
            args.push(db.to_string());
        }
        if let Some(vis) = req.youtube_visibility.as_ref().map(|x| x.trim()).filter(|x| !x.is_empty()) {
            args.push("--visibility".to_string());
            args.push(vis.to_ascii_lowercase());
        }
        let ch_id = req
            .youtube_channel_id
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .or_else(|| {
                let c = cfg.youtube_channel_id.trim();
                (!c.is_empty()).then_some(c)
            });
        if let Some(cid) = ch_id {
            args.push("--channel-id".to_string());
            args.push(cid.to_string());
        }
        let fb_id = req
            .facebook_page_id
            .as_deref()
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .or_else(|| {
                let c = cfg.facebook_page_id.trim();
                (!c.is_empty()).then_some(c)
            });
        if let Some(pid) = fb_id {
            args.push("--fb-page-id".to_string());
            args.push(pid.to_string());
        }
        if let Some(pname) = resolve_setting(req.facebook_page_name.as_deref(), &cfg.facebook_page_name) {
            args.push("--fb-page-name".to_string());
            args.push(pname.to_string());
        }
        if let Some(ig) = resolve_setting(req.instagram_handle.as_deref(), &cfg.instagram_handle) {
            args.push("--ig-handle".to_string());
            args.push(ig.trim_start_matches('@').to_string());
        }
        if let Some(th) = resolve_setting(req.threads_handle.as_deref(), &cfg.threads_handle) {
            args.push("--threads-handle".to_string());
            args.push(th.trim_start_matches('@').to_string());
        }
        if let Some(h) = req.hook_text.as_ref().map(|x| x.trim()).filter(|x| !x.is_empty()) {
            args.push("--hook".to_string());
            args.push(h.to_string());
        }
        if let Some(cr) = req.credit.as_ref().map(|x| x.trim()).filter(|x| !x.is_empty()) {
            args.push("--credit".to_string());
            args.push(cr.to_string());
        }
        if !cfg.page_dir.trim().is_empty() {
            args.push("--page-dir".to_string());
            args.push(cfg.page_dir.trim().to_string());
        }

        let mut child = match spawn_python_cmd(&py_bin, &args) {
            Ok(c) => c,
            Err(e) => {
                let rec = PublishRecord {
                    project_folder: req.folder_name.clone(),
                    platform: platform.clone(),
                    status: "failed".into(),
                    mode: req.mode.clone(),
                    profile_id: profile_id.clone(),
                    updated_at_ms: unix_ms(),
                    message: format!("Không khởi chạy được worker: {e}"),
                    screenshot_path: String::new(),
                    scheduled_at: req.schedule.clone().unwrap_or_default(),
                };
                let _ = save_history_record(&rec);
                results.push(rec);
                continue;
            }
        };

        if let Ok(mut g) = active_pid_cell().lock() {
            *g = child.id();
        }

        let stdout = child.stdout.take();
        let stderr = child.stderr.take();
        let mut final_rec: Option<PublishRecord> = None;

        if let Some(out) = stdout {
            let mut lines = BufReader::new(out).lines();
            while let Ok(Some(line)) = lines.next_line().await {
                if let Ok(ev) = serde_json::from_str::<Value>(&line) {
                    let ev_type = ev.get("type").and_then(|x| x.as_str()).unwrap_or("log");
                    let msg = ev.get("message").and_then(|x| x.as_str()).unwrap_or("").to_string();
                    let shot = ev.get("screenshot").and_then(|x| x.as_str()).unwrap_or("").to_string();
                    let status = ev.get("status").and_then(|x| x.as_str()).unwrap_or("").to_string();
                    let sched = ev.get("scheduled_at").and_then(|x| x.as_str()).unwrap_or("").to_string();

                    if ev_type == "result" {
                        final_rec = Some(PublishRecord {
                            project_folder: req.folder_name.clone(),
                            platform: platform.clone(),
                            status: if status.is_empty() { "failed".into() } else { status.clone() },
                            mode: req.mode.clone(),
                            profile_id: profile_id.clone(),
                            updated_at_ms: unix_ms(),
                            message: msg.clone(),
                            screenshot_path: shot.clone(),
                            scheduled_at: if sched.is_empty() {
                                req.schedule.clone().unwrap_or_default()
                            } else {
                                sched
                            },
                        });
                    }

                    emit(
                        &app,
                        PublisherEventPayload {
                            kind: ev_type.to_string(),
                            folder_name: req.folder_name.clone(),
                            platform: platform.clone(),
                            status,
                            message: msg,
                            screenshot: shot,
                        },
                    );
                } else if !line.trim().is_empty() {
                    emit(
                        &app,
                        PublisherEventPayload {
                            kind: "log".into(),
                            folder_name: req.folder_name.clone(),
                            platform: platform.clone(),
                            status: String::new(),
                            message: line,
                            screenshot: String::new(),
                        },
                    );
                }
            }
        }

        let mut stderr_buf = String::new();
        if let Some(err_stream) = stderr {
            let mut lines = BufReader::new(err_stream).lines();
            while let Ok(Some(line)) = lines.next_line().await {
                if !stderr_buf.is_empty() {
                    stderr_buf.push('\n');
                }
                stderr_buf.push_str(&line);
            }
        }

        let exit_status = child.wait().await;
        if let Ok(mut g) = active_pid_cell().lock() {
            *g = None;
        }

        let rec = final_rec.unwrap_or_else(|| {
            let ok = exit_status.as_ref().map(|s| s.success()).unwrap_or(false);
            PublishRecord {
                project_folder: req.folder_name.clone(),
                platform: platform.clone(),
                status: if CANCEL_FLAG.load(Ordering::SeqCst) {
                    "cancelled".into()
                } else if ok {
                    "preview_ready".into()
                } else {
                    "failed".into()
                },
                mode: req.mode.clone(),
                profile_id: profile_id.clone(),
                updated_at_ms: unix_ms(),
                message: if !stderr_buf.is_empty() {
                    stderr_buf
                } else if CANCEL_FLAG.load(Ordering::SeqCst) {
                    "Đã dừng theo yêu cầu người dùng.".into()
                } else {
                    "Worker kết thúc.".into()
                },
                screenshot_path: String::new(),
                scheduled_at: req.schedule.clone().unwrap_or_default(),
            }
        });

        let _ = save_history_record(&rec);
        emit(
            &app,
            PublisherEventPayload {
                kind: "result".into(),
                folder_name: req.folder_name.clone(),
                platform: platform.clone(),
                status: rec.status.clone(),
                message: rec.message.clone(),
                screenshot: rec.screenshot_path.clone(),
            },
        );
        results.push(rec);
    }

    Ok(results)
}

// ---------------------------------------------------------------------------
// AI Niche Scout & 100% Closed-Loop Auto-Pipeline
// ---------------------------------------------------------------------------

const DEFAULT_HVIDEO_URL: &str = "http://127.0.0.1:8788";
const DEFAULT_HVIDEO_EXE: &str = r"D:\Hvideo-Portable\Hvideo.exe";

fn default_hvideo_url() -> String {
    DEFAULT_HVIDEO_URL.to_string()
}

fn default_hvideo_exe() -> String {
    DEFAULT_HVIDEO_EXE.to_string()
}

fn default_auto_publish_mode() -> String {
    "publish".to_string()
}

fn default_min_viral_score() -> i64 {
    75
}

fn default_max_per_run() -> usize {
    3
}

fn default_interval_minutes() -> u64 {
    60
}

fn default_true() -> bool {
    true
}

fn default_max_age_hours() -> f64 {
    168.0
}

fn default_max_duration_sec() -> f64 {
    600.0
}

fn default_per_source_limit() -> usize {
    12
}

fn default_age_hours() -> f64 {
    24.0
}

fn default_verdict() -> String {
    "pending".to_string()
}

fn default_candidate_status() -> String {
    "discovered".to_string()
}

fn default_target_lang() -> String {
    "vi".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct ScoutSettings {
    #[serde(default = "default_hvideo_url")]
    pub hvideo_url: String,
    #[serde(default = "default_hvideo_exe")]
    pub hvideo_exe_path: String,
    pub auto_pipeline_enabled: bool,
    #[serde(default = "default_auto_publish_mode")]
    pub auto_publish_mode: String,
}

impl Default for ScoutSettings {
    fn default() -> Self {
        Self {
            hvideo_url: default_hvideo_url(),
            hvideo_exe_path: default_hvideo_exe(),
            auto_pipeline_enabled: false,
            auto_publish_mode: default_auto_publish_mode(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct ScoutCampaign {
    pub id: String,
    pub name: String,
    pub niche_preset_id: String,
    pub profile_id: String,
    pub platforms: Vec<String>,
    pub keywords: Vec<String>,
    pub channel_urls: Vec<String>,
    #[serde(default = "default_min_viral_score")]
    pub min_viral_score: i64,
    #[serde(default = "default_max_per_run")]
    pub max_per_run: usize,
    #[serde(default = "default_interval_minutes")]
    pub interval_minutes: u64,
    #[serde(default = "default_true")]
    pub auto_push_hvideo: bool,
    #[serde(default = "default_true")]
    pub auto_schedule_publish: bool,
    pub target_publish_platforms: Vec<String>,
    #[serde(default = "default_max_age_hours")]
    pub max_age_hours: f64,
    #[serde(default = "default_max_duration_sec")]
    pub max_duration_sec: f64,
    #[serde(default = "default_per_source_limit")]
    pub per_source_limit: usize,
    #[serde(default = "default_true")]
    pub enabled: bool,
    pub last_run_ms: u64,
    #[serde(default = "default_true")]
    pub auto_ai_keywords: bool,
    #[serde(default)]
    pub last_ai_summary: String,
    #[serde(default)]
    pub trending_angles: Vec<String>,
    #[serde(default = "default_target_lang")]
    pub target_lang: String,
    #[serde(default = "default_true")]
    pub avoid_same_platform_repost: bool,
    #[serde(default = "default_true")]
    pub highlight_mode: bool,
    #[serde(default)]
    pub tts_engine: String,
}

impl Default for ScoutCampaign {
    fn default() -> Self {
        Self {
            id: String::new(),
            name: "Chiến dịch Niche mới".to_string(),
            niche_preset_id: String::new(),
            profile_id: String::new(),
            platforms: vec!["tiktok".into(), "douyin".into(), "youtube".into()],
            keywords: Vec::new(),
            channel_urls: Vec::new(),
            min_viral_score: default_min_viral_score(),
            max_per_run: default_max_per_run(),
            interval_minutes: default_interval_minutes(),
            auto_push_hvideo: true,
            auto_schedule_publish: true,
            target_publish_platforms: vec!["tiktok".into(), "youtube".into(), "facebook".into()],
            max_age_hours: default_max_age_hours(),
            max_duration_sec: default_max_duration_sec(),
            per_source_limit: default_per_source_limit(),
            enabled: true,
            last_run_ms: 0,
            auto_ai_keywords: true,
            last_ai_summary: String::new(),
            trending_angles: Vec::new(),
            target_lang: default_target_lang(),
            avoid_same_platform_repost: true,
            highlight_mode: true,
            tts_engine: String::new(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct ScoutCandidate {
    pub id: String,
    pub campaign_id: String,
    pub niche_id: String,
    pub platform: String,
    pub url: String,
    pub download_url: String,
    pub title: String,
    pub author: String,
    pub author_url: String,
    pub thumbnail_url: String,
    pub views: u64,
    pub likes: u64,
    pub comments: u64,
    pub shares: u64,
    pub duration_sec: f64,
    pub published_at: f64,
    #[serde(default = "default_age_hours")]
    pub age_hours: f64,
    pub views_per_hour: f64,
    pub engagement_rate: f64,
    pub has_heatmap: bool,
    pub base_viral_score: i64,
    pub viral_score: i64,
    #[serde(default = "default_verdict")]
    pub ai_verdict: String,
    pub ai_title_vi: String,
    pub ai_hook_vi: String,
    pub ai_hashtags: Vec<String>,
    pub ai_reason: String,
    pub hvideo_project_id: Option<i64>,
    #[serde(default = "default_candidate_status")]
    pub status: String,
    pub discovered_at_ms: u64,
}

impl Default for ScoutCandidate {
    fn default() -> Self {
        Self {
            id: String::new(),
            campaign_id: String::new(),
            niche_id: String::new(),
            platform: String::new(),
            url: String::new(),
            download_url: String::new(),
            title: String::new(),
            author: String::new(),
            author_url: String::new(),
            thumbnail_url: String::new(),
            views: 0,
            likes: 0,
            comments: 0,
            shares: 0,
            duration_sec: 0.0,
            published_at: 0.0,
            age_hours: default_age_hours(),
            views_per_hour: 0.0,
            engagement_rate: 0.0,
            has_heatmap: false,
            base_viral_score: 0,
            viral_score: 0,
            ai_verdict: default_verdict(),
            ai_title_vi: String::new(),
            ai_hook_vi: String::new(),
            ai_hashtags: Vec::new(),
            ai_reason: String::new(),
            hvideo_project_id: None,
            status: default_candidate_status(),
            discovered_at_ms: 0,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ScoutState {
    pub settings: ScoutSettings,
    pub campaigns: Vec<ScoutCampaign>,
    pub candidates: Vec<ScoutCandidate>,
    pub seen_ids: Vec<String>,
}

#[derive(Debug, Clone, Serialize)]
pub struct ScoutEventPayload {
    pub kind: String,
    pub campaign_id: String,
    pub platform: String,
    pub message: String,
    pub candidate_id: String,
    pub project_id: Option<i64>,
}

#[derive(Debug, Clone, Serialize)]
pub struct ScoutSyncResult {
    pub hvideo_online: bool,
    pub active_hvideo_jobs: usize,
    pub updated_candidates: usize,
    pub auto_scheduled: Vec<String>,
    pub logs: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ScoutPushResult {
    pub state: ScoutState,
    pub pushed_count: usize,
    pub skipped_duplicates: usize,
    pub linked_existing: usize,
    pub skipped_titles: Vec<String>,
    pub errors: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HvideoJobSummary {
    pub id: i64,
    pub title: String,
    pub status: String,
    pub current_stage: i32,
    pub progress_percent: i32,
    pub status_message: String,
    pub error_message: String,
    pub source_url: String,
    pub scout_candidate_id: String,
    pub scout_campaign_id: String,
    pub elapsed_sec: Option<f64>,
    pub eta_sec: Option<f64>,
    pub updated_at: String,
    pub is_active: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HvideoJobsSnapshot {
    pub online: bool,
    pub url: String,
    pub total_count: usize,
    pub active_count: usize,
    pub paused_count: usize,
    pub jobs: Vec<HvideoJobSummary>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HvideoControlResult {
    pub ok: bool,
    pub action: String,
    pub project_id: i64,
    pub pending: bool,
    pub message: String,
    pub state: Option<ScoutState>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HvideoShutdownResult {
    pub stopped: bool,
    pub pid: Option<u32>,
    pub message: String,
}

fn scout_push_inflight() -> &'static Mutex<HashSet<String>> {
    static CELL: OnceLock<Mutex<HashSet<String>>> = OnceLock::new();
    CELL.get_or_init(|| Mutex::new(HashSet::new()))
}

fn active_scout_campaigns() -> &'static Mutex<HashSet<String>> {
    static CELL: OnceLock<Mutex<HashSet<String>>> = OnceLock::new();
    CELL.get_or_init(|| Mutex::new(HashSet::new()))
}

fn active_scout_pids() -> &'static Mutex<HashMap<String, Vec<u32>>> {
    static CELL: OnceLock<Mutex<HashMap<String, Vec<u32>>>> = OnceLock::new();
    CELL.get_or_init(|| Mutex::new(HashMap::new()))
}

fn cancelled_scout_campaigns() -> &'static Mutex<HashSet<String>> {
    static CELL: OnceLock<Mutex<HashSet<String>>> = OnceLock::new();
    CELL.get_or_init(|| Mutex::new(HashSet::new()))
}

fn scout_state_write_lock() -> &'static Mutex<()> {
    static LOCK: OnceLock<Mutex<()>> = OnceLock::new();
    LOCK.get_or_init(|| Mutex::new(()))
}

fn scout_cancel_notify() -> &'static tokio::sync::Notify {
    static NOTIFY: OnceLock<tokio::sync::Notify> = OnceLock::new();
    NOTIFY.get_or_init(tokio::sync::Notify::new)
}

fn is_scout_cancelled(campaign_id: &str) -> bool {
    cancelled_scout_campaigns()
        .lock()
        .map(|s| s.contains(campaign_id))
        .unwrap_or(false)
}

fn clear_scout_cancelled(campaign_id: &str) {
    if let Ok(mut s) = cancelled_scout_campaigns().lock() {
        s.remove(campaign_id);
    }
}

fn register_scout_campaign(campaign_id: &str) {
    if let Ok(mut s) = active_scout_campaigns().lock() {
        s.insert(campaign_id.to_string());
    }
}

fn unregister_scout_campaign(campaign_id: &str) {
    if let Ok(mut s) = active_scout_campaigns().lock() {
        s.remove(campaign_id);
    }
}

fn register_scout_pid(campaign_id: &str, pid: u32) {
    if let Ok(mut map) = active_scout_pids().lock() {
        map.entry(campaign_id.to_string()).or_default().push(pid);
    }
}

fn unregister_scout_pid(campaign_id: &str, pid: u32) {
    if let Ok(mut map) = active_scout_pids().lock() {
        if let Some(list) = map.get_mut(campaign_id) {
            list.retain(|&p| p != pid);
            if list.is_empty() {
                map.remove(campaign_id);
            }
        }
    }
}

async fn wait_for_scout_cancel(campaign_id: &str) {
    loop {
        let notified = scout_cancel_notify().notified();
        if is_scout_cancelled(campaign_id) {
            return;
        }
        notified.await;
    }
}

struct ScoutCampaignGuard(String);

impl Drop for ScoutCampaignGuard {
    fn drop(&mut self) {
        unregister_scout_campaign(&self.0);
    }
}

pub(crate) fn kill_pid_tree(pid: u32) {
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        let _ = std::process::Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .creation_flags(0x0800_0000)
            .output();
    }
    #[cfg(not(windows))]
    {
        let _ = std::process::Command::new("kill")
            .args(["-TERM", &pid.to_string()])
            .output();
    }
}

pub(crate) fn scout_state_path() -> Result<PathBuf> {
    Ok(publisher_dir()?.join("scout.json"))
}

pub(crate) fn load_scout_state_inner() -> Result<ScoutState> {
    let path = scout_state_path()?;
    if !path.is_file() {
        return Ok(ScoutState::default());
    }
    let body = fs::read_to_string(&path)?;
    Ok(serde_json::from_str(&body).unwrap_or_default())
}

pub(crate) fn is_profile_busy_in_publisher(profile_id: &str) -> bool {
    if active_publish_profiles()
        .lock()
        .map(|s| s.contains(profile_id))
        .unwrap_or(false)
    {
        return true;
    }
    let active_camps: HashSet<String> = active_scout_campaigns()
        .lock()
        .map(|s| s.clone())
        .unwrap_or_default();
    if active_camps.is_empty() {
        return false;
    }
    if let Ok(state) = load_scout_state_inner() {
        let cfg = load_config_inner().unwrap_or_default();
        for camp in state.campaigns {
            if !active_camps.contains(&camp.id) {
                continue;
            }
            let pid = (!camp.profile_id.trim().is_empty())
                .then(|| camp.profile_id.trim().to_string())
                .or_else(|| {
                    cfg.niche_presets
                        .iter()
                        .find(|p| p.id == camp.niche_preset_id)
                        .and_then(|p| p.default_profile_id.clone())
                        .filter(|s| !s.trim().is_empty())
                })
                .or_else(|| cfg.default_profile_id.clone().filter(|s| !s.trim().is_empty()));
            if pid.as_deref() == Some(profile_id) {
                return true;
            }
        }
    }
    false
}

fn save_scout_state_inner(state: &ScoutState) -> Result<()> {
    let path = scout_state_path()?;
    fs::write(&path, serde_json::to_string_pretty(state)?)?;
    Ok(())
}

fn emit_scout(app: &AppHandle, payload: ScoutEventPayload) {
    let _ = app.emit("scout:event", payload);
}

fn platform_needs_cdp(platform: &str) -> bool {
    matches!(
        platform.trim().to_ascii_lowercase().as_str(),
        "tiktok" | "douyin" | "facebook" | "xiaohongshu"
    )
}

fn campaign_needs_cdp(camp: &ScoutCampaign) -> bool {
    camp.platforms.iter().any(|p| platform_needs_cdp(p))
        || camp.channel_urls.iter().any(|u| {
            let low = u.to_ascii_lowercase();
            low.contains("tiktok.com")
                || low.contains("douyin.com")
                || low.contains("facebook.com")
                || low.contains("fb.com")
                || low.contains("xiaohongshu.com")
                || low.contains("xhslink.com")
        })
}

fn merge_scout_summary(state: &mut ScoutState, incoming: Vec<ScoutCandidate>, new_seen_ids: Vec<String>) {
    for cand in incoming {
        if cand.id.is_empty() {
            continue;
        }
        if let Some(existing) = state.candidates.iter_mut().find(|c| c.id == cand.id) {
            let prev_proj = existing.hvideo_project_id;
            let prev_status = existing.status.clone();
            *existing = cand;
            if existing.hvideo_project_id.is_none() {
                existing.hvideo_project_id = prev_proj;
            }
            if existing.status == "discovered" && prev_status != "discovered" && !prev_status.is_empty() {
                existing.status = prev_status;
            }
        } else {
            state.candidates.push(cand);
        }
    }
    state
        .candidates
        .sort_by(|a, b| b.viral_score.cmp(&a.viral_score).then_with(|| b.views.cmp(&a.views)));

    let mut per_camp_counts: HashMap<String, usize> = HashMap::new();
    state.candidates.retain(|c| {
        if c.hvideo_project_id.is_some() || c.status != "discovered" {
            let count = per_camp_counts.entry(c.campaign_id.clone()).or_insert(0);
            *count += 1;
            return true;
        }
        let count = per_camp_counts.entry(c.campaign_id.clone()).or_insert(0);
        if *count < 100 {
            *count += 1;
            true
        } else {
            false
        }
    });
    if state.candidates.len() > 600 {
        state.candidates.truncate(600);
    }
    for sid in new_seen_ids {
        if !sid.is_empty() && !state.seen_ids.iter().any(|x| x == &sid) {
            state.seen_ids.push(sid);
        }
    }
    if state.seen_ids.len() > 2000 {
        let drop_n = state.seen_ids.len() - 2000;
        state.seen_ids.drain(0..drop_n);
    }
}

struct ScoutRunOutput {
    candidates: Vec<ScoutCandidate>,
    new_seen_ids: Vec<String>,
    discovered_keywords: Vec<String>,
    discovered_channels: Vec<String>,
    ai_strategy: Option<Value>,
}

fn json_string_vec(val: &Value, key: &str) -> Vec<String> {
    val.get(key)
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|x| x.as_str().map(|s| s.trim().to_string()))
                .filter(|s| !s.is_empty())
                .collect()
        })
        .unwrap_or_default()
}

fn resolve_niche_and_profile_names(
    camp: &ScoutCampaign,
    cfg: &PublisherConfig,
    resolved_profile_id: Option<&str>,
) -> (String, String) {
    let niche_name = cfg
        .niche_presets
        .iter()
        .find(|p| p.id == camp.niche_preset_id)
        .map(|p| p.name.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| camp.name.trim().to_string());

    let profile_name = resolved_profile_id
        .and_then(|pid| {
            crate::space::profile::list_all()
                .ok()
                .and_then(|list| list.into_iter().find(|m| m.id == pid))
                .map(|m| m.name.trim().to_string())
        })
        .unwrap_or_default();

    (niche_name, profile_name)
}

pub(crate) fn append_niche_context_args(
    args: &mut Vec<String>,
    niche_name: &str,
    profile_name: &str,
    cfg: &PublisherConfig,
) {
    if !niche_name.trim().is_empty() {
        args.push("--niche-name".to_string());
        args.push(niche_name.trim().to_string());
    }
    if !profile_name.trim().is_empty() {
        args.push("--profile-name".to_string());
        args.push(profile_name.trim().to_string());
    }
    if !cfg.outbox_dir.trim().is_empty() {
        args.push("--outbox-dir".to_string());
        args.push(cfg.outbox_dir.trim().to_string());
    }
    if !cfg.page_dir.trim().is_empty() {
        args.push("--page-dir".to_string());
        args.push(cfg.page_dir.trim().to_string());
    }
    if let Ok(hp) = history_path() {
        args.push("--history-file".to_string());
        args.push(hp.to_string_lossy().into_owned());
    }
    if let Ok(sp) = scout_state_path() {
        args.push("--scout-file".to_string());
        args.push(sp.to_string_lossy().into_owned());
    }
}

async fn run_scout_python(
    app: &AppHandle,
    campaign_id: &str,
    py_bin: &str,
    args: &[String],
) -> Result<ScoutRunOutput> {
    if is_scout_cancelled(campaign_id) {
        anyhow::bail!("Đã dừng tiến trình AI Scout theo yêu cầu.");
    }

    let mut child = spawn_python_cmd(py_bin, args)?;
    let child_pid = child.id();
    if let Some(pid) = child_pid {
        register_scout_pid(campaign_id, pid);
    }

    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let mut output = ScoutRunOutput {
        candidates: Vec::new(),
        new_seen_ids: Vec::new(),
        discovered_keywords: Vec::new(),
        discovered_channels: Vec::new(),
        ai_strategy: None,
    };

    let mut cancelled = false;
    if let Some(out) = stdout {
        let mut lines = BufReader::new(out).lines();
        loop {
            if is_scout_cancelled(campaign_id) {
                cancelled = true;
                break;
            }
            tokio::select! {
                biased;
                _ = wait_for_scout_cancel(campaign_id) => {
                    cancelled = true;
                    break;
                }
                next = lines.next_line() => {
                    match next {
                        Ok(Some(line)) => {
                            if let Ok(ev) = serde_json::from_str::<Value>(&line) {
                                let kind = ev.get("type").and_then(|v| v.as_str()).unwrap_or("scout_log");
                                let plat = ev.get("platform").and_then(|v| v.as_str()).unwrap_or("").to_string();
                                let msg = ev.get("message").and_then(|v| v.as_str()).unwrap_or("").to_string();
                                let cid = ev.get("candidate_id").and_then(|v| v.as_str()).unwrap_or("").to_string();
                                let pid = ev.get("project_id").and_then(|v| v.as_i64());
                                let ev_camp = ev
                                    .get("campaign_id")
                                    .and_then(|v| v.as_str())
                                    .filter(|s| !s.is_empty())
                                    .unwrap_or(campaign_id)
                                    .to_string();

                                if kind == "scout_strategy" {
                                    output.ai_strategy = Some(ev.clone());
                                }
                                if kind == "scout_summary" {
                                    if let Some(arr) = ev.get("candidates").and_then(|v| v.as_array()) {
                                        for row in arr {
                                            if let Ok(c) = serde_json::from_value::<ScoutCandidate>(row.clone()) {
                                                output.candidates.push(c);
                                            }
                                        }
                                    }
                                    output.new_seen_ids = json_string_vec(&ev, "new_seen_ids");
                                    output.discovered_keywords = json_string_vec(&ev, "discovered_keywords");
                                    output.discovered_channels = json_string_vec(&ev, "discovered_channels");
                                    if let Some(st) = ev.get("ai_strategy") {
                                        if !st.is_null() {
                                            output.ai_strategy = Some(st.clone());
                                        }
                                    }
                                }

                                if !msg.is_empty() || kind == "scout_summary" || kind == "scout_pushed" || kind == "scout_captcha" {
                                    emit_scout(
                                        app,
                                        ScoutEventPayload {
                                            kind: kind.to_string(),
                                            campaign_id: ev_camp,
                                            platform: plat,
                                            message: msg,
                                            candidate_id: cid,
                                            project_id: pid,
                                        },
                                    );
                                }
                            } else if !line.trim().is_empty() {
                                emit_scout(
                                    app,
                                    ScoutEventPayload {
                                        kind: "scout_log".into(),
                                        campaign_id: campaign_id.to_string(),
                                        platform: "scout".into(),
                                        message: line,
                                        candidate_id: String::new(),
                                        project_id: None,
                                    },
                                );
                            }
                        }
                        Ok(None) | Err(_) => break,
                    }
                }
            }
        }
    }

    if cancelled || is_scout_cancelled(campaign_id) {
        if let Some(pid) = child_pid {
            unregister_scout_pid(campaign_id, pid);
            kill_pid_tree(pid);
        }
        let _ = child.kill().await;
        anyhow::bail!("Đã dừng tiến trình AI Scout theo yêu cầu.");
    }

    let mut stderr_buf = String::new();
    if let Some(err_stream) = stderr {
        let mut lines = BufReader::new(err_stream).lines();
        loop {
            tokio::select! {
                biased;
                _ = wait_for_scout_cancel(campaign_id) => {
                    cancelled = true;
                    break;
                }
                next = lines.next_line() => {
                    match next {
                        Ok(Some(line)) => {
                            if !stderr_buf.is_empty() {
                                stderr_buf.push('\n');
                            }
                            stderr_buf.push_str(&line);
                        }
                        Ok(None) | Err(_) => break,
                    }
                }
            }
        }
    }

    if cancelled || is_scout_cancelled(campaign_id) {
        if let Some(pid) = child_pid {
            unregister_scout_pid(campaign_id, pid);
            kill_pid_tree(pid);
        }
        let _ = child.kill().await;
        anyhow::bail!("Đã dừng tiến trình AI Scout theo yêu cầu.");
    }

    let status = tokio::select! {
        biased;
        _ = wait_for_scout_cancel(campaign_id) => {
            if let Some(pid) = child_pid {
                unregister_scout_pid(campaign_id, pid);
                kill_pid_tree(pid);
            }
            let _ = child.kill().await;
            anyhow::bail!("Đã dừng tiến trình AI Scout theo yêu cầu.");
        }
        res = child.wait() => res?,
    };
    if let Some(pid) = child_pid {
        unregister_scout_pid(campaign_id, pid);
    }

    if is_scout_cancelled(campaign_id) {
        anyhow::bail!("Đã dừng tiến trình AI Scout theo yêu cầu.");
    }
    if !status.success() {
        let detail = if !stderr_buf.trim().is_empty() {
            stderr_buf.trim().to_string()
        } else {
            format!("Worker thoát với mã lỗi {:?}", status.code())
        };
        anyhow::bail!(detail);
    }

    Ok(output)
}

#[tauri::command]
pub fn scout_get_state() -> Result<ScoutState, String> {
    load_scout_state_inner().map_err(|e| e.to_string())
}

#[tauri::command]
pub fn scout_save_settings(settings: ScoutSettings) -> Result<ScoutSettings, String> {
    let _guard = scout_state_write_lock()
        .lock()
        .unwrap_or_else(|e| e.into_inner());
    let mut state = load_scout_state_inner().map_err(|e| e.to_string())?;
    state.settings = settings.clone();
    save_scout_state_inner(&state).map_err(|e| e.to_string())?;
    Ok(settings)
}

#[tauri::command]
pub fn scout_save_campaign(mut campaign: ScoutCampaign) -> Result<ScoutState, String> {
    let _guard = scout_state_write_lock()
        .lock()
        .unwrap_or_else(|e| e.into_inner());
    let mut state = load_scout_state_inner().map_err(|e| e.to_string())?;
    if campaign.id.trim().is_empty() {
        campaign.id = format!("camp-{}", uuid::Uuid::new_v4().simple());
    }
    if let Some(slot) = state.campaigns.iter_mut().find(|c| c.id == campaign.id) {
        *slot = campaign;
    } else {
        state.campaigns.push(campaign);
    }
    save_scout_state_inner(&state).map_err(|e| e.to_string())?;
    Ok(state)
}

#[tauri::command]
pub fn scout_delete_campaign(campaign_id: String) -> Result<ScoutState, String> {
    let _guard = scout_state_write_lock()
        .lock()
        .unwrap_or_else(|e| e.into_inner());
    let mut state = load_scout_state_inner().map_err(|e| e.to_string())?;
    state.campaigns.retain(|c| c.id != campaign_id);
    save_scout_state_inner(&state).map_err(|e| e.to_string())?;
    Ok(state)
}

#[tauri::command]
pub fn scout_clear_candidates(campaign_id: Option<String>) -> Result<ScoutState, String> {
    let _guard = scout_state_write_lock()
        .lock()
        .unwrap_or_else(|e| e.into_inner());
    let mut state = load_scout_state_inner().map_err(|e| e.to_string())?;
    match campaign_id.as_deref().map(str::trim).filter(|s| !s.is_empty()) {
        Some(cid) => state.candidates.retain(|c| c.campaign_id != cid),
        None => state.candidates.clear(),
    }
    save_scout_state_inner(&state).map_err(|e| e.to_string())?;
    Ok(state)
}

#[tauri::command]
pub fn scout_cancel_run(app: AppHandle, campaign_id: Option<String>) -> Result<(), String> {
    let target_id = campaign_id
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string());

    if let Some(cid) = target_id {
        if let Ok(mut cancelled) = cancelled_scout_campaigns().lock() {
            cancelled.insert(cid.clone());
        }
        let pids_to_kill = active_scout_pids()
            .lock()
            .ok()
            .and_then(|mut map| map.remove(&cid))
            .unwrap_or_default();
        for pid in pids_to_kill {
            kill_pid_tree(pid);
        }
        emit_scout(
            &app,
            ScoutEventPayload {
                kind: "scout_log".into(),
                campaign_id: cid,
                platform: "scout".into(),
                message: "Đã nhận lệnh dừng — đang ngắt chiến dịch AI Scout...".into(),
                candidate_id: String::new(),
                project_id: None,
            },
        );
    } else {
        let mut all_ids: Vec<String> = active_scout_campaigns()
            .lock()
            .map(|s| s.iter().cloned().collect())
            .unwrap_or_default();
        let pid_map_entries: Vec<(String, Vec<u32>)> = active_scout_pids()
            .lock()
            .map(|mut map| map.drain().collect())
            .unwrap_or_default();
        for (cid, _) in &pid_map_entries {
            if !all_ids.iter().any(|x| x == cid) {
                all_ids.push(cid.clone());
            }
        }
        if let Ok(mut cancelled) = cancelled_scout_campaigns().lock() {
            for cid in &all_ids {
                cancelled.insert(cid.clone());
            }
        }
        for (_, pids) in pid_map_entries {
            for pid in pids {
                kill_pid_tree(pid);
            }
        }
        emit_scout(
            &app,
            ScoutEventPayload {
                kind: "scout_log".into(),
                campaign_id: String::new(),
                platform: "scout".into(),
                message: "Đã nhận lệnh dừng tất cả — đang ngắt các tiến trình AI Scout...".into(),
                candidate_id: String::new(),
                project_id: None,
            },
        );
    }

    scout_cancel_notify().notify_waiters();
    Ok(())
}

#[tauri::command]
pub async fn scout_set_browser_visibility(profile_id: String, visible: bool) -> Result<String, String> {
    let pid = profile_id.trim().to_string();
    if pid.is_empty() {
        return Err("Chưa gắn Browser Profile cho chiến dịch này.".into());
    }
    let state_str = if visible { "normal" } else { "minimized" };
    let tracker = crate::process::Tracker::shared();
    if !visible {
        if !tracker.is_running(&pid) {
            return Ok("minimized".into());
        }
        if let Some(os_pid) = tracker.pid_of(&pid) {
            if crate::process::minimize_windows(os_pid) {
                return Ok("minimized".into());
            }
        }
        let cdp_url = tracker
            .cdp(&pid)
            .map(|c| c.web_socket_debugger_url)
            .ok_or_else(|| "Trình duyệt profile hiện không chạy với cổng CDP để thu nhỏ.".to_string())?;
        let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
        let py_bin = resolve_python_bin(&cli_path);
        let args = vec![
            "-u".to_string(),
            cli_path.to_string_lossy().into_owned(),
            "window-state".to_string(),
            "--cdp-url".to_string(),
            cdp_url,
            "--state".to_string(),
            "minimized".to_string(),
        ];
        let child = spawn_python_cmd(&py_bin, &args).map_err(|e| e.to_string())?;
        let output = child.wait_with_output().await.map_err(|e| e.to_string())?;
        if !output.status.success() {
            let stderr = String::from_utf8_lossy(&output.stderr);
            return Err(format!("Không thu nhỏ được cửa sổ trình duyệt: {stderr}"));
        }
        return Ok("minimized".into());
    }

    let mut win32_focused = false;
    if tracker.is_running(&pid) {
        if let Some(os_pid) = tracker.pid_of(&pid) {
            win32_focused = crate::process::focus_windows(os_pid);
        }
    }
    let cdp_url = ensure_profile_cdp_opts(&pid, false).await.map_err(|e| e.to_string())?;
    let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
    let py_bin = resolve_python_bin(&cli_path);
    let args = vec![
        "-u".to_string(),
        cli_path.to_string_lossy().into_owned(),
        "window-state".to_string(),
        "--cdp-url".to_string(),
        cdp_url,
        "--state".to_string(),
        state_str.to_string(),
    ];
    let child = spawn_python_cmd(&py_bin, &args).map_err(|e| e.to_string())?;
    let output = child.wait_with_output().await.map_err(|e| e.to_string())?;
    if let Some(os_pid) = tracker.pid_of(&pid) {
        if crate::process::focus_windows(os_pid) {
            win32_focused = true;
        }
    }
    if !output.status.success() && !win32_focused {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!("Không bật được cửa sổ trình duyệt: {stderr}"));
    }
    Ok("normal".into())
}

#[tauri::command]
pub async fn scout_check_hvideo() -> Result<Value, String> {
    let state = load_scout_state_inner().map_err(|e| e.to_string())?;
    let base = state.settings.hvideo_url.trim().trim_end_matches('/').to_string();
    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(3))
        .build()
        .map_err(|e| e.to_string())?;

    let health_resp = client.get(format!("{base}/api/health")).send().await;
    let Ok(resp) = health_resp else {
        return Ok(serde_json::json!({
            "online": false,
            "url": base,
            "project_count": 0
        }));
    };
    if !resp.status().is_success() {
        return Ok(serde_json::json!({
            "online": false,
            "url": base,
            "project_count": 0
        }));
    }
    let health_json: Value = resp.json().await.unwrap_or_else(|_| serde_json::json!({}));
    let mut project_count = 0usize;
    if let Ok(pr) = client.get(format!("{base}/api/projects")).send().await {
        if pr.status().is_success() {
            if let Ok(pv) = pr.json::<Value>().await {
                project_count = pv
                    .get("projects")
                    .and_then(|x| x.as_array())
                    .map(|a| a.len())
                    .unwrap_or(0);
            }
        }
    }
    Ok(serde_json::json!({
        "online": true,
        "url": base,
        "service": health_json.get("service").and_then(|x| x.as_str()).unwrap_or("hvideo"),
        "project_count": project_count
    }))
}

#[tauri::command]
pub async fn scout_run_campaign(
    app: AppHandle,
    campaign_id: String,
    dry_run: Option<bool>,
) -> Result<ScoutState, String> {
    clear_scout_cancelled(&campaign_id);
    register_scout_campaign(&campaign_id);
    let _camp_guard = ScoutCampaignGuard(campaign_id.clone());

    let state = load_scout_state_inner().map_err(|e| e.to_string())?;
    let cfg = load_config_inner().unwrap_or_default();
    let camp = state
        .campaigns
        .iter()
        .find(|c| c.id == campaign_id)
        .cloned()
        .ok_or_else(|| format!("Không tìm thấy chiến dịch '{campaign_id}'."))?;

    let resolved_profile = (!camp.profile_id.trim().is_empty())
        .then(|| camp.profile_id.trim().to_string())
        .or_else(|| {
            cfg.niche_presets
                .iter()
                .find(|p| p.id == camp.niche_preset_id)
                .and_then(|p| p.default_profile_id.clone())
                .filter(|s| !s.trim().is_empty())
        })
        .or_else(|| cfg.default_profile_id.clone().filter(|s| !s.trim().is_empty()));

    let (niche_name, profile_name) =
        resolve_niche_and_profile_names(&camp, &cfg, resolved_profile.as_deref());

    let mark_campaign_timestamp = || {
        let _guard = scout_state_write_lock()
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        if let Ok(mut fresh) = load_scout_state_inner() {
            if let Some(slot) = fresh.campaigns.iter_mut().find(|c| c.id == camp.id) {
                slot.last_run_ms = unix_ms();
                let _ = save_scout_state_inner(&fresh);
            }
        }
    };

    let mut cdp_url: Option<String> = None;
    if campaign_needs_cdp(&camp) {
        if let Some(pid) = resolved_profile.as_deref() {
            emit_scout(
                &app,
                ScoutEventPayload {
                    kind: "scout_log".into(),
                    campaign_id: camp.id.clone(),
                    platform: "cdp".into(),
                    message: format!("Đang kết nối CDP tới Profile {pid} để quét chống anti-bot..."),
                    candidate_id: String::new(),
                    project_id: None,
                },
            );
            let cdp_fut = ensure_profile_cdp_opts(pid, true);
            tokio::pin!(cdp_fut);
            let cdp_outcome = tokio::select! {
                biased;
                _ = wait_for_scout_cancel(&camp.id) => {
                    mark_campaign_timestamp();
                    return Err("Đã dừng tiến trình AI Scout theo yêu cầu.".into());
                }
                res = &mut cdp_fut => res,
            };
            match cdp_outcome {
                Ok(ws) => cdp_url = Some(ws),
                Err(e) => emit_scout(
                    &app,
                    ScoutEventPayload {
                        kind: "scout_log".into(),
                        campaign_id: camp.id.clone(),
                        platform: "cdp".into(),
                        message: format!("Không bật được CDP ({e}) — chuyển sang chế độ không CDP."),
                        candidate_id: String::new(),
                        project_id: None,
                    },
                ),
            }
        }
    }

    if is_scout_cancelled(&camp.id) {
        mark_campaign_timestamp();
        return Err("Đã dừng tiến trình AI Scout theo yêu cầu.".into());
    }

    let pdir = publisher_dir().map_err(|e| e.to_string())?;
    let camp_file = pdir.join(format!("scout_campaign_{}.json", camp.id));
    let seen_file = pdir.join(format!("scout_seen_{}.json", camp.id));
    fs::write(&camp_file, serde_json::to_string_pretty(&camp).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;
    fs::write(&seen_file, serde_json::to_string(&state.seen_ids).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;

    let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
    let py_bin = resolve_python_bin(&cli_path);
    let mut args = vec![
        "-u".to_string(),
        cli_path.to_string_lossy().into_owned(),
        "scout-run".to_string(),
        "--campaign-file".to_string(),
        camp_file.to_string_lossy().into_owned(),
        "--seen-file".to_string(),
        seen_file.to_string_lossy().into_owned(),
        "--hvideo-url".to_string(),
        state.settings.hvideo_url.clone(),
        "--hvideo-exe".to_string(),
        state.settings.hvideo_exe_path.clone(),
    ];
    append_niche_context_args(&mut args, &niche_name, &profile_name, &cfg);
    if let Some(ws) = cdp_url {
        args.push("--cdp-url".to_string());
        args.push(ws);
    }
    if dry_run.unwrap_or(false) {
        args.push("--dry-run".to_string());
    }

    let run_out = match run_scout_python(&app, &camp.id, &py_bin, &args).await {
        Ok(out) => out,
        Err(e) => {
            mark_campaign_timestamp();
            return Err(e.to_string());
        }
    };

    let saved_state = {
        let _guard = scout_state_write_lock()
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let mut latest_state = load_scout_state_inner().map_err(|e| e.to_string())?;
        merge_scout_summary(&mut latest_state, run_out.candidates, run_out.new_seen_ids);
        if let Some(slot) = latest_state.campaigns.iter_mut().find(|c| c.id == camp.id) {
            slot.last_run_ms = unix_ms();
            if slot.auto_ai_keywords || slot.keywords.is_empty() {
                for kw in run_out.discovered_keywords {
                    if slot.keywords.len() >= 10 {
                        break;
                    }
                    if !slot.keywords.iter().any(|x| x.eq_ignore_ascii_case(&kw)) {
                        slot.keywords.push(kw);
                    }
                }
            }
            if slot.auto_ai_keywords || slot.channel_urls.is_empty() {
                for ch in run_out.discovered_channels {
                    if slot.channel_urls.len() >= 15 {
                        break;
                    }
                    if !slot.channel_urls.iter().any(|x| x.eq_ignore_ascii_case(&ch)) {
                        slot.channel_urls.push(ch);
                    }
                }
            }
            if let Some(strat) = run_out.ai_strategy {
                if let Some(summary) = strat.get("summary").and_then(|v| v.as_str()) {
                    if !summary.trim().is_empty() {
                        slot.last_ai_summary = summary.trim().to_string();
                    }
                }
                let angles = json_string_vec(&strat, "trending_angles");
                if !angles.is_empty() {
                    slot.trending_angles = angles;
                }
            }
        }
        save_scout_state_inner(&latest_state).map_err(|e| e.to_string())?;
        latest_state
    };
    Ok(saved_state)
}

#[tauri::command]
pub async fn scout_suggest_strategy(
    app: AppHandle,
    campaign: ScoutCampaign,
) -> Result<Value, String> {
    let camp_id = if campaign.id.trim().is_empty() {
        "draft"
    } else {
        campaign.id.as_str()
    };
    clear_scout_cancelled(camp_id);
    register_scout_campaign(camp_id);
    let _camp_guard = ScoutCampaignGuard(camp_id.to_string());

    let state = load_scout_state_inner().map_err(|e| e.to_string())?;
    let cfg = load_config_inner().unwrap_or_default();

    let resolved_profile = (!campaign.profile_id.trim().is_empty())
        .then(|| campaign.profile_id.trim().to_string())
        .or_else(|| {
            cfg.niche_presets
                .iter()
                .find(|p| p.id == campaign.niche_preset_id)
                .and_then(|p| p.default_profile_id.clone())
                .filter(|s| !s.trim().is_empty())
        })
        .or_else(|| cfg.default_profile_id.clone().filter(|s| !s.trim().is_empty()));

    let (niche_name, profile_name) =
        resolve_niche_and_profile_names(&campaign, &cfg, resolved_profile.as_deref());

    let pdir = publisher_dir().map_err(|e| e.to_string())?;
    let camp_file = pdir.join(format!("scout_suggest_{camp_id}.json"));
    fs::write(&camp_file, serde_json::to_string_pretty(&campaign).map_err(|e| e.to_string())?)
        .map_err(|e| e.to_string())?;

    let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
    let py_bin = resolve_python_bin(&cli_path);
    let mut args = vec![
        "-u".to_string(),
        cli_path.to_string_lossy().into_owned(),
        "scout-suggest".to_string(),
        "--campaign-file".to_string(),
        camp_file.to_string_lossy().into_owned(),
        "--hvideo-url".to_string(),
        state.settings.hvideo_url.clone(),
        "--hvideo-exe".to_string(),
        state.settings.hvideo_exe_path.clone(),
    ];
    append_niche_context_args(&mut args, &niche_name, &profile_name, &cfg);

    let out = run_scout_python(&app, camp_id, &py_bin, &args)
        .await
        .map_err(|e| e.to_string())?;
    out.ai_strategy
        .ok_or_else(|| "AI không trả về chiến lược từ khóa/kênh đối thủ.".to_string())
}

fn hvideo_start_lock() -> &'static tokio::sync::Mutex<()> {
    static CELL: OnceLock<tokio::sync::Mutex<()>> = OnceLock::new();
    CELL.get_or_init(|| tokio::sync::Mutex::new(()))
}

fn resolve_hvideo_root_dir(hvideo_exe_path: &str) -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    let raw = hvideo_exe_path.trim();
    if !raw.is_empty() {
        let p = PathBuf::from(raw);
        if p.is_dir() {
            candidates.push(p);
        } else if let Some(parent) = p.parent() {
            let is_bin = parent
                .file_name()
                .and_then(|n| n.to_str())
                .map(|n| n.eq_ignore_ascii_case("bin"))
                .unwrap_or(false);
            if is_bin {
                if let Some(root) = parent.parent() {
                    candidates.push(root.to_path_buf());
                }
            }
            candidates.push(parent.to_path_buf());
        }
    }
    let default_root = PathBuf::from(r"D:\Hvideo-Portable");
    if default_root.is_dir() && !candidates.iter().any(|c| c == &default_root) {
        candidates.push(default_root);
    }
    candidates.into_iter().find(|root| {
        root.join("backend").join("main.py").is_file()
            || root.join("bin").join("hvideo.exe").is_file()
    })
}

fn resolve_hvideo_headless_python(hvideo_root: &Path) -> Option<PathBuf> {
    [
        PathBuf::from("runtime").join("python").join("python.exe"),
        PathBuf::from("runtime").join("python").join("pythonw.exe"),
        PathBuf::from(".venv").join("Scripts").join("python.exe"),
    ]
    .into_iter()
    .map(|rel| hvideo_root.join(rel))
    .find(|cand| cand.is_file())
}

fn apply_hvideo_headless_env(cmd: &mut std::process::Command, hvideo_root: &Path) {
    let tmp_dir = hvideo_root.join("workspace").join(".tmp");
    let logs_dir = hvideo_root.join("workspace").join("logs");
    let _ = fs::create_dir_all(&tmp_dir);
    let _ = fs::create_dir_all(&logs_dir);

    cmd.current_dir(hvideo_root)
        .env("TMP", &tmp_dir)
        .env("TEMP", &tmp_dir)
        .env("PYTHONUTF8", "1")
        .env("PYTHONIOENCODING", "utf-8")
        .env("HVIDEO_ROOT", hvideo_root);

    let extra_bins = [
        hvideo_root.join("runtime").join("bin"),
        hvideo_root.join("bin"),
        hvideo_root.join("runtime").join("python"),
        hvideo_root.join("runtime").join("python").join("Scripts"),
    ];
    let cur_path = std::env::var("PATH").unwrap_or_default();
    let cur_low = cur_path.to_ascii_lowercase();
    let mut parts: Vec<String> = extra_bins
        .into_iter()
        .filter(|p| p.is_dir())
        .map(|p| p.to_string_lossy().into_owned())
        .filter(|s| !cur_low.contains(&s.to_ascii_lowercase()))
        .collect();
    if !cur_path.is_empty() {
        parts.push(cur_path);
    }
    if !parts.is_empty() {
        cmd.env("PATH", parts.join(";"));
    }

    let cur_pp = std::env::var("PYTHONPATH").unwrap_or_default();
    let root_str = hvideo_root.to_string_lossy().into_owned();
    if !cur_pp.to_ascii_lowercase().contains(&root_str.to_ascii_lowercase()) {
        let next_pp = if cur_pp.is_empty() {
            root_str
        } else {
            format!("{root_str};{cur_pp}")
        };
        cmd.env("PYTHONPATH", next_pp);
    }
}

async fn check_hvideo_health_fast(client: &reqwest::Client, base_url: &str) -> bool {
    let url = format!("{base_url}/api/health");
    matches!(client.get(url).send().await, Ok(resp) if resp.status().is_success())
}

async fn ensure_hvideo_headless(
    app: &AppHandle,
    campaign_id: &str,
    hvideo_url: &str,
    hvideo_exe_path: &str,
) -> Result<String, String> {
    let raw_base = hvideo_url.trim().trim_end_matches('/');
    let base = if raw_base.is_empty() {
        "http://127.0.0.1:8788".to_string()
    } else {
        raw_base.to_string()
    };

    let probe_client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_millis(1200))
        .build()
        .map_err(|e| e.to_string())?;
    if check_hvideo_health_fast(&probe_client, &base).await {
        return Ok(base);
    }

    let _lock = hvideo_start_lock().lock().await;
    if check_hvideo_health_fast(&probe_client, &base).await {
        return Ok(base);
    }

    let hvideo_root = resolve_hvideo_root_dir(hvideo_exe_path).ok_or_else(|| {
        format!(
            "Không kết nối được Hvideo API tại {base} và không tìm thấy thư mục cài đặt Hvideo ({hvideo_exe_path})."
        )
    })?;

    let parsed = url::Url::parse(&base).ok();
    let host = parsed
        .as_ref()
        .and_then(|u| u.host_str())
        .unwrap_or("127.0.0.1")
        .to_string();
    let port = parsed
        .as_ref()
        .and_then(|u| u.port_or_known_default())
        .unwrap_or(8788);

    let py_exe = resolve_hvideo_headless_python(&hvideo_root);
    let main_py = hvideo_root.join("backend").join("main.py");
    let cli_exe = hvideo_root.join("bin").join("hvideo.exe");

    let logs_dir = hvideo_root.join("workspace").join("logs");
    let _ = fs::create_dir_all(&logs_dir);
    let log_file = fs::OpenOptions::new()
        .create(true)
        .append(true)
        .open(logs_dir.join("server.log"))
        .ok();

    let mut cmd = if let (Some(py), true) = (py_exe, main_py.is_file()) {
        emit_scout(
            app,
            ScoutEventPayload {
                kind: "scout_log".into(),
                campaign_id: campaign_id.to_string(),
                platform: "hvideo".into(),
                message: format!(
                    "Đang khởi chạy ngầm Hvideo API ({host}:{port}) — không mở cửa sổ..."
                ),
                candidate_id: String::new(),
                project_id: None,
            },
        );
        let mut c = std::process::Command::new(py);
        c.args([
            "-m",
            "uvicorn",
            "backend.main:app",
            "--host",
            &host,
            "--port",
            &port.to_string(),
        ]);
        c
    } else if cli_exe.is_file() {
        emit_scout(
            app,
            ScoutEventPayload {
                kind: "scout_log".into(),
                campaign_id: campaign_id.to_string(),
                platform: "hvideo".into(),
                message: "Đang khởi chạy ngầm Hvideo Server CLI (headless)...".into(),
                candidate_id: String::new(),
                project_id: None,
            },
        );
        let mut c = std::process::Command::new(cli_exe);
        c.args(["server", "start", "--no-tray"]);
        c
    } else {
        return Err(format!(
            "Không tìm thấy Python runtime hoặc Hvideo CLI headless trong {}.",
            hvideo_root.display()
        ));
    };

    apply_hvideo_headless_env(&mut cmd, &hvideo_root);
    cmd.stdin(Stdio::null());
    if let Some(ref f) = log_file {
        if let Ok(out_f) = f.try_clone() {
            cmd.stdout(Stdio::from(out_f));
        } else {
            cmd.stdout(Stdio::null());
        }
        if let Ok(err_f) = f.try_clone() {
            cmd.stderr(Stdio::from(err_f));
        } else {
            cmd.stderr(Stdio::null());
        }
    } else {
        cmd.stdout(Stdio::null()).stderr(Stdio::null());
    }

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        // CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        cmd.creation_flags(0x0800_0000 | 0x0000_0008 | 0x0000_0200);
    }

    let _child = cmd
        .spawn()
        .map_err(|e| format!("Không khởi chạy được Hvideo API ngầm: {e}"))?;

    let deadline = tokio::time::Instant::now() + std::time::Duration::from_secs(25);
    while tokio::time::Instant::now() < deadline {
        if check_hvideo_health_fast(&probe_client, &base).await {
            emit_scout(
                app,
                ScoutEventPayload {
                    kind: "scout_log".into(),
                    campaign_id: campaign_id.to_string(),
                    platform: "hvideo".into(),
                    message: "Hvideo API ngầm đã sẵn sàng.".into(),
                    candidate_id: String::new(),
                    project_id: None,
                },
            );
            return Ok(base);
        }
        tokio::time::sleep(std::time::Duration::from_millis(350)).await;
    }

    Err(format!(
        "Đã khởi chạy Hvideo API ngầm tại {} nhưng {base} không phản hồi sau 25 giây.",
        hvideo_root.display()
    ))
}

fn host_matches(host: &str, domain: &str) -> bool {
    host == domain || host.ends_with(&format!(".{domain}"))
}

fn detect_source_platform(source_url: &str, candidate_id: &str) -> String {
    if let Ok(parsed) = url::Url::parse(source_url.trim()) {
        if let Some(host) = parsed.host_str().map(str::to_ascii_lowercase) {
            if host_matches(&host, "youtube.com") || host_matches(&host, "youtu.be") {
                return "youtube".to_string();
            }
            if host_matches(&host, "tiktok.com") {
                return "tiktok".to_string();
            }
            if host_matches(&host, "facebook.com")
                || host_matches(&host, "fb.watch")
                || host_matches(&host, "fb.com")
            {
                return "facebook".to_string();
            }
            if host_matches(&host, "instagram.com") {
                return "instagram".to_string();
            }
            if host_matches(&host, "threads.com") || host_matches(&host, "threads.net") {
                return "threads".to_string();
            }
            if host_matches(&host, "x.com") || host_matches(&host, "twitter.com") {
                return "x".to_string();
            }
            if host_matches(&host, "douyin.com") || host_matches(&host, "iesdouyin.com") {
                return "douyin".to_string();
            }
            if host_matches(&host, "bilibili.com") || host_matches(&host, "b23.tv") {
                return "bilibili".to_string();
            }
            if host_matches(&host, "xiaohongshu.com") || host_matches(&host, "xhslink.com") {
                return "xiaohongshu".to_string();
            }
        }
    }
    if let Some((prefix, _)) = candidate_id.trim().split_once(':') {
        let p = prefix.trim().to_ascii_lowercase();
        if !p.is_empty() {
            return p;
        }
    }
    String::new()
}

fn filter_target_platforms(
    targets: &[String],
    source_platform: &str,
    avoid_same_platform: bool,
) -> Vec<String> {
    let mut out = Vec::new();
    for raw in targets {
        let p = raw.trim().to_ascii_lowercase();
        if p.is_empty() || out.contains(&p) {
            continue;
        }
        if avoid_same_platform && !source_platform.is_empty() && p == source_platform {
            continue;
        }
        out.push(p);
    }
    out
}

fn campaign_avoids_same_platform(campaigns: &[ScoutCampaign], campaign_id: &str) -> bool {
    let cid = campaign_id.trim();
    if cid.is_empty() {
        return true;
    }
    campaigns
        .iter()
        .find(|c| c.id == cid)
        .map(|c| c.avoid_same_platform_repost)
        .unwrap_or(true)
}

fn build_hvideo_project_payload(cand: &ScoutCandidate, camp: &ScoutCampaign) -> Value {
    let is_en = camp
        .target_lang
        .trim()
        .to_ascii_lowercase()
        .starts_with("en");
    let target_lang = if is_en { "en" } else { "vi" };
    let raw_title = if !cand.ai_title_vi.trim().is_empty() {
        cand.ai_title_vi.trim()
    } else if !cand.title.trim().is_empty() {
        cand.title.trim()
    } else if is_en {
        "Viral Short"
    } else {
        "Video Viral"
    };
    let title: String = raw_title.chars().take(90).collect();
    let raw_hook = if !cand.ai_hook_vi.trim().is_empty() {
        cand.ai_hook_vi.trim()
    } else {
        title.as_str()
    };
    let hook_text: String = raw_hook.chars().take(56).collect();
    let base_targets: Vec<String> = if camp.target_publish_platforms.is_empty() {
        vec!["tiktok".into(), "youtube".into(), "facebook".into()]
    } else {
        camp.target_publish_platforms.clone()
    };
    let detected = detect_source_platform(&cand.url, &cand.id);
    let src_plat = if !cand.platform.trim().is_empty() {
        cand.platform.trim().to_ascii_lowercase()
    } else {
        detected
    };
    let targets = filter_target_platforms(&base_targets, &src_plat, camp.avoid_same_platform_repost);

    let raw_tts = camp.tts_engine.trim().to_ascii_lowercase();
    let eff_tts = if !raw_tts.is_empty() {
        raw_tts
    } else if is_en {
        "edge-tts".to_string()
    } else {
        "vieneu".to_string()
    };

    let asr_config = if is_en {
        serde_json::json!({
            "target_lang": "en",
            "tts_engine": eff_tts,
            "rewrite_script": true,
            "strict_publish_gate": false,
        })
    } else {
        serde_json::json!({
            "target_lang": "vi",
            "tts_engine": eff_tts,
            "separate_vocals": true,
            "diarization_enabled": true,
            "rewrite_script": false,
            "strict_publish_gate": false,
        })
    };

    serde_json::json!({
        "title": title,
        "source_url": cand.url,
        "tts_engine": eff_tts,
        "asr_config": asr_config,
        "video_settings": {
            "aspect_ratio": "9:16",
            "background_mode": "blur",
            "highlight_mode": camp.highlight_mode,
            "highlight_min_sec": 35.0,
            "highlight_max_sec": 58.0,
            "highlight_trigger_sec": 65.0,
        },
        "publish_meta": {
            "niche_id": camp.niche_preset_id,
            "scout_campaign_id": camp.id,
            "scout_candidate_id": cand.id,
            "source_platform": src_plat,
            "target_lang": target_lang,
            "auto_schedule": camp.auto_schedule_publish,
            "ai_title": title,
            "hook_text": hook_text,
            "ai_hashtags": cand.ai_hashtags,
            "target_platforms": targets,
            "direct_video_url": cand.download_url,
        },
        "auto_start": true,
        "auto_publish": true,
    })
}

struct PushInflightGuard(Vec<String>);

impl Drop for PushInflightGuard {
    fn drop(&mut self) {
        if self.0.is_empty() {
            return;
        }
        if let Ok(mut guard) = scout_push_inflight().lock() {
            for id in &self.0 {
                guard.remove(id);
            }
        }
    }
}

fn extract_trailing_digits(seg: &str) -> Option<&str> {
    let trimmed = seg.trim();
    if trimmed.len() >= 6 && trimmed.len() <= 25 && trimmed.chars().all(|c| c.is_ascii_digit()) {
        Some(trimmed)
    } else {
        None
    }
}

fn normalize_source_url_key(raw: &str) -> String {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return String::new();
    }
    let Ok(parsed) = url::Url::parse(trimmed) else {
        return trimmed.to_ascii_lowercase();
    };
    let host = parsed
        .host_str()
        .unwrap_or("")
        .to_ascii_lowercase();
    let host_no_www = host.strip_prefix("www.").unwrap_or(&host).to_string();
    let segments: Vec<&str> = parsed
        .path_segments()
        .map(|s| s.filter(|x| !x.is_empty()).collect())
        .unwrap_or_default();

    if host_matches(&host, "youtube.com") || host_matches(&host, "youtu.be") {
        if host_matches(&host, "youtu.be") {
            if let Some(first) = segments.first() {
                if !first.is_empty() {
                    return format!("youtube:{first}");
                }
            }
        }
        for (idx, seg) in segments.iter().enumerate() {
            if matches!(seg.to_ascii_lowercase().as_str(), "shorts" | "live" | "embed") {
                if let Some(vid) = segments.get(idx + 1) {
                    if !vid.is_empty() {
                        return format!("youtube:{vid}");
                    }
                }
            }
        }
        for (k, v) in parsed.query_pairs() {
            if k == "v" && !v.trim().is_empty() {
                return format!("youtube:{}", v.trim());
            }
        }
    } else if host_matches(&host, "tiktok.com") {
        for (idx, seg) in segments.iter().enumerate() {
            if matches!(seg.to_ascii_lowercase().as_str(), "video" | "photo") {
                if let Some(vid) = segments.get(idx + 1).and_then(|s| extract_trailing_digits(s)) {
                    return format!("tiktok:{vid}");
                }
            }
        }
    } else if host_matches(&host, "douyin.com") || host_matches(&host, "iesdouyin.com") {
        for (idx, seg) in segments.iter().enumerate() {
            if matches!(seg.to_ascii_lowercase().as_str(), "video" | "note") {
                if let Some(vid) = segments.get(idx + 1).and_then(|s| extract_trailing_digits(s)) {
                    return format!("douyin:{vid}");
                }
            }
        }
        for (k, v) in parsed.query_pairs() {
            if k == "modal_id" {
                if let Some(vid) = extract_trailing_digits(v.as_ref()) {
                    return format!("douyin:{vid}");
                }
            }
        }
    } else if host_matches(&host, "facebook.com")
        || host_matches(&host, "fb.watch")
        || host_matches(&host, "fb.com")
    {
        for (idx, seg) in segments.iter().enumerate() {
            if matches!(seg.to_ascii_lowercase().as_str(), "reel" | "videos") {
                if let Some(vid) = segments.get(idx + 1).and_then(|s| extract_trailing_digits(s)) {
                    return format!("facebook:{vid}");
                }
            }
        }
        for (k, v) in parsed.query_pairs() {
            if k == "v" {
                if let Some(vid) = extract_trailing_digits(v.as_ref()) {
                    return format!("facebook:{vid}");
                }
            }
        }
    } else if host_matches(&host, "bilibili.com") || host_matches(&host, "b23.tv") {
        for seg in &segments {
            let low = seg.to_ascii_lowercase();
            if (low.starts_with("bv") && seg.len() >= 10)
                || (low.starts_with("av") && seg[2..].chars().all(|c| c.is_ascii_digit()))
            {
                return format!("bilibili:{seg}");
            }
        }
    } else if host_matches(&host, "xiaohongshu.com") || host_matches(&host, "xhslink.com") {
        for (idx, seg) in segments.iter().enumerate() {
            if matches!(seg.to_ascii_lowercase().as_str(), "explore" | "item") {
                if let Some(vid) = segments.get(idx + 1) {
                    if vid.len() >= 16 && vid.chars().all(|c| c.is_ascii_hexdigit()) {
                        return format!("xiaohongshu:{}", vid.to_ascii_lowercase());
                    }
                }
            }
        }
    }

    let path = parsed.path().trim_end_matches('/');
    let mut query_kv: Vec<(String, String)> = parsed
        .query_pairs()
        .filter_map(|(k, v)| {
            let kl = k.to_ascii_lowercase();
            if kl.starts_with("utm_")
                || matches!(
                    kl.as_str(),
                    "si"
                        | "feature"
                        | "pp"
                        | "t"
                        | "is_from_webapp"
                        | "sender_device"
                        | "fbclid"
                        | "igshid"
                        | "igsh"
                        | "_r"
                        | "_t"
                )
            {
                None
            } else {
                Some((kl, v.into_owned()))
            }
        })
        .collect();
    query_kv.sort();
    if query_kv.is_empty() {
        format!("{host_no_www}{path}")
    } else {
        let qs = query_kv
            .into_iter()
            .map(|(k, v)| format!("{k}={v}"))
            .collect::<Vec<_>>()
            .join("&");
        format!("{host_no_www}{path}?{qs}")
    }
}

fn is_hvideo_active_status(st: &str) -> bool {
    matches!(
        st.trim().to_ascii_lowercase().as_str(),
        "queued"
            | "downloading"
            | "separating"
            | "transcribing"
            | "ocr_scanning"
            | "translating"
            | "synthesizing"
            | "mixing"
            | "rendering"
            | "publishing"
    )
}

fn map_hvideo_status_to_candidate(hst: &str) -> &'static str {
    match hst.trim().to_ascii_lowercase().as_str() {
        "published" => "ready_outbox",
        "paused" => "paused",
        "failed" | "error" => "failed",
        _ => "rendering",
    }
}

fn resolve_hvideo_base_url(raw_url: &str) -> String {
    let trimmed = raw_url.trim().trim_end_matches('/');
    if trimmed.is_empty() {
        "http://127.0.0.1:8788".to_string()
    } else {
        trimmed.to_string()
    }
}

#[tauri::command]
pub async fn scout_push_candidates(
    app: AppHandle,
    campaign_id: String,
    candidate_ids: Vec<String>,
    force: Option<bool>,
) -> Result<ScoutPushResult, String> {
    let force = force.unwrap_or(false);
    let state = load_scout_state_inner().map_err(|e| e.to_string())?;

    let mut seen_req: HashSet<String> = HashSet::new();
    let mut ordered_ids: Vec<String> = Vec::new();
    for id in candidate_ids {
        if !id.is_empty() && seen_req.insert(id.clone()) {
            ordered_ids.push(id);
        }
    }

    let targets: Vec<ScoutCandidate> = ordered_ids
        .iter()
        .filter_map(|id| state.candidates.iter().find(|c| c.id == *id).cloned())
        .collect();
    if targets.is_empty() {
        return Err("Chưa có video ứng viên hợp lệ được chọn.".into());
    }

    let mut acquired_inflight: Vec<String> = Vec::new();
    let mut skipped_duplicates = 0usize;
    let mut linked_existing = 0usize;
    let mut skipped_titles: Vec<String> = Vec::new();
    let mut active_targets: Vec<ScoutCandidate> = Vec::new();

    {
        let mut inflight = scout_push_inflight()
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        for cand in targets {
            if !inflight.insert(cand.id.clone()) {
                skipped_duplicates += 1;
                let title: String = cand.title.chars().take(64).collect();
                skipped_titles.push(title.clone());
                emit_scout(
                    &app,
                    ScoutEventPayload {
                        kind: "scout_log".into(),
                        campaign_id: cand.campaign_id.clone(),
                        platform: "hvideo".into(),
                        message: format!(
                            "Bỏ qua đẩy trùng '{title}' — đang có lượt đẩy khác chạy song song."
                        ),
                        candidate_id: cand.id.clone(),
                        project_id: cand.hvideo_project_id,
                    },
                );
                continue;
            }
            acquired_inflight.push(cand.id.clone());
            active_targets.push(cand);
        }
    }
    let _inflight_guard = PushInflightGuard(acquired_inflight);

    let mut remaining_targets: Vec<ScoutCandidate> = Vec::new();
    for cand in active_targets {
        if !force
            && matches!(
                cand.status.as_str(),
                "scheduled" | "published" | "ready_outbox"
            )
        {
            skipped_duplicates += 1;
            let short_title: String = cand
                .ai_title_vi
                .trim()
                .chars()
                .take(64)
                .collect::<String>();
            let title_label = if short_title.is_empty() {
                cand.title.chars().take(64).collect::<String>()
            } else {
                short_title
            };
            skipped_titles.push(title_label.clone());
            emit_scout(
                &app,
                ScoutEventPayload {
                    kind: "scout_log".into(),
                    campaign_id: cand.campaign_id.clone(),
                    platform: "hvideo".into(),
                    message: format!(
                        "Bỏ qua đẩy trùng '{title_label}' — video đã ở trạng thái {}.",
                        cand.status
                    ),
                    candidate_id: cand.id.clone(),
                    project_id: cand.hvideo_project_id,
                },
            );
            continue;
        }
        remaining_targets.push(cand);
    }

    if remaining_targets.is_empty() {
        return Ok(ScoutPushResult {
            state,
            pushed_count: 0,
            skipped_duplicates,
            linked_existing,
            skipped_titles,
            errors: Vec::new(),
        });
    }

    let base = ensure_hvideo_headless(
        &app,
        &campaign_id,
        &state.settings.hvideo_url,
        &state.settings.hvideo_exe_path,
    )
    .await?;

    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(20))
        .build()
        .map_err(|e| e.to_string())?;
    let post_url = format!("{base}/api/projects");

    // Preload existing non-failed Hvideo projects so server-side duplicates are never created.
    let mut existing_by_pid: HashMap<i64, String> = HashMap::new();
    let mut existing_by_cand_id: HashMap<String, (i64, String)> = HashMap::new();
    let mut existing_by_url: HashMap<String, (i64, String)> = HashMap::new();

    if !force {
        if let Ok(list_resp) = client.get(&post_url).send().await {
            if list_resp.status().is_success() {
                if let Ok(val) = list_resp.json::<Value>().await {
                    if let Some(arr) = val.get("projects").and_then(|x| x.as_array()) {
                        for p in arr {
                            let Some(pid) = p.get("id").and_then(|x| x.as_i64()) else {
                                continue;
                            };
                            let st = p
                                .get("status")
                                .and_then(|x| x.as_str())
                                .unwrap_or("")
                                .trim()
                                .to_ascii_lowercase();
                            if matches!(st.as_str(), "failed" | "error") {
                                continue;
                            }
                            existing_by_pid.insert(pid, st.clone());
                            if let Some(cid) = p
                                .get("publish_meta")
                                .and_then(|m| m.get("scout_candidate_id"))
                                .and_then(|x| x.as_str())
                                .map(str::trim)
                                .filter(|s| !s.is_empty())
                            {
                                existing_by_cand_id
                                    .entry(cid.to_string())
                                    .or_insert_with(|| (pid, st.clone()));
                            }
                            if let Some(src_url) = p.get("source_url").and_then(|x| x.as_str()) {
                                let ukey = normalize_source_url_key(src_url);
                                if !ukey.is_empty() {
                                    existing_by_url
                                        .entry(ukey)
                                        .or_insert_with(|| (pid, st.clone()));
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    let mut batch_url_keys: HashSet<String> = HashSet::new();
    let mut updated_candidates: Vec<ScoutCandidate> = Vec::with_capacity(remaining_targets.len());
    let mut new_seen_ids: Vec<String> = Vec::with_capacity(remaining_targets.len());
    let mut pushed_count = 0usize;
    let mut errors: Vec<String> = Vec::new();

    for mut cand in remaining_targets {
        let camp = state
            .campaigns
            .iter()
            .find(|c| c.id == cand.campaign_id)
            .or_else(|| state.campaigns.iter().find(|c| c.id == campaign_id))
            .cloned()
            .unwrap_or_else(|| ScoutCampaign {
                id: campaign_id.clone(),
                ..Default::default()
            });

        let raw_short_title = if !cand.ai_title_vi.trim().is_empty() {
            cand.ai_title_vi.trim()
        } else {
            cand.title.trim()
        };
        let short_title: String = raw_short_title.chars().take(64).collect();
        let url_key = normalize_source_url_key(&cand.url);

        if !force {
            let matched_existing: Option<(i64, String)> = cand
                .hvideo_project_id
                .and_then(|pid| existing_by_pid.get(&pid).map(|st| (pid, st.clone())))
                .or_else(|| existing_by_cand_id.get(&cand.id).cloned())
                .or_else(|| (!url_key.is_empty()).then(|| existing_by_url.get(&url_key).cloned()).flatten());

            if let Some((existing_pid, existing_st)) = matched_existing {
                cand.hvideo_project_id = Some(existing_pid);
                if !matches!(cand.status.as_str(), "scheduled" | "published") {
                    cand.status = map_hvideo_status_to_candidate(&existing_st).to_string();
                }
                if !cand.id.is_empty() {
                    new_seen_ids.push(cand.id.clone());
                }
                skipped_duplicates += 1;
                linked_existing += 1;
                skipped_titles.push(short_title.clone());
                emit_scout(
                    &app,
                    ScoutEventPayload {
                        kind: "scout_log".into(),
                        campaign_id: camp.id.clone(),
                        platform: "hvideo".into(),
                        message: format!(
                            "Bỏ qua đẩy trùng '{short_title}' — đã có Project #{existing_pid} ({existing_st}) trên Hvideo."
                        ),
                        candidate_id: cand.id.clone(),
                        project_id: Some(existing_pid),
                    },
                );
                updated_candidates.push(cand);
                continue;
            }

            if !url_key.is_empty() && batch_url_keys.contains(&url_key) {
                skipped_duplicates += 1;
                skipped_titles.push(short_title.clone());
                emit_scout(
                    &app,
                    ScoutEventPayload {
                        kind: "scout_log".into(),
                        campaign_id: camp.id.clone(),
                        platform: "hvideo".into(),
                        message: format!(
                            "Bỏ qua đẩy trùng '{short_title}' — trùng URL trong cùng đợt đẩy."
                        ),
                        candidate_id: cand.id.clone(),
                        project_id: None,
                    },
                );
                continue;
            }
        }

        let eff_max_dur = if camp.max_duration_sec > 0.0 {
            camp.max_duration_sec.min(900.0)
        } else {
            600.0
        };
        if cand.duration_sec > eff_max_dur {
            let msg = format!(
                "Chặn '{short_title}' — dài {:.1} phút (vượt giới hạn tối đa {:.1} phút cho video ngắn).",
                cand.duration_sec / 60.0,
                eff_max_dur / 60.0
            );
            errors.push(msg.clone());
            skipped_titles.push(short_title.clone());
            emit_scout(
                &app,
                ScoutEventPayload {
                    kind: "scout_log".into(),
                    campaign_id: camp.id.clone(),
                    platform: "hvideo".into(),
                    message: msg,
                    candidate_id: cand.id.clone(),
                    project_id: None,
                },
            );
            continue;
        }

        let payload = build_hvideo_project_payload(&cand, &camp);
        let resp = match client.post(&post_url).json(&payload).send().await {
            Ok(r) => r,
            Err(e) => {
                errors.push(format!("{} ({e})", cand.id));
                continue;
            }
        };
        if !resp.status().is_success() {
            let status = resp.status();
            let body = resp.text().await.unwrap_or_default();
            errors.push(format!("{} (HTTP {status}: {body})", cand.id));
            continue;
        }
        let val: Value = resp.json().await.unwrap_or_else(|_| Value::Null);
        let pid = val
            .get("project")
            .and_then(|p| p.get("id"))
            .or_else(|| val.get("id"))
            .and_then(|x| x.as_i64());

        if let Some(p) = pid {
            existing_by_pid.insert(p, "queued".to_string());
            if !cand.id.is_empty() {
                existing_by_cand_id.insert(cand.id.clone(), (p, "queued".to_string()));
            }
            if !url_key.is_empty() {
                existing_by_url.insert(url_key.clone(), (p, "queued".to_string()));
            }
        }
        if !url_key.is_empty() {
            batch_url_keys.insert(url_key);
        }

        cand.hvideo_project_id = pid;
        cand.status = "queued_hvideo".to_string();
        if !cand.id.is_empty() {
            new_seen_ids.push(cand.id.clone());
        }
        pushed_count += 1;

        let pushed_title: String = payload
            .get("title")
            .and_then(|v| v.as_str())
            .unwrap_or(&cand.title)
            .chars()
            .take(64)
            .collect();
        let pid_label = pid.map(|n| format!("#{n}")).unwrap_or_else(|| "?".into());
        emit_scout(
            &app,
            ScoutEventPayload {
                kind: "scout_pushed".into(),
                campaign_id: camp.id.clone(),
                platform: "hvideo".into(),
                message: format!(
                    "Đã đẩy '{pushed_title}' sang Hvideo API ngầm (Project {pid_label})"
                ),
                candidate_id: cand.id.clone(),
                project_id: pid,
            },
        );
        updated_candidates.push(cand);
    }

    if pushed_count == 0 && skipped_duplicates == 0 && !errors.is_empty() {
        return Err(format!(
            "Không đẩy được video sang Hvideo API: {}",
            errors.join("; ")
        ));
    }

    let saved_state = if updated_candidates.is_empty() && new_seen_ids.is_empty() {
        load_scout_state_inner().map_err(|e| e.to_string())?
    } else {
        let _guard = scout_state_write_lock()
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let mut latest_state = load_scout_state_inner().map_err(|e| e.to_string())?;
        merge_scout_summary(&mut latest_state, updated_candidates, new_seen_ids);
        save_scout_state_inner(&latest_state).map_err(|e| e.to_string())?;
        latest_state
    };
    Ok(ScoutPushResult {
        state: saved_state,
        pushed_count,
        skipped_duplicates,
        linked_existing,
        skipped_titles,
        errors,
    })
}

#[tauri::command]
pub async fn scout_sync_pipeline(
    app: AppHandle,
    schedule_slots: Vec<String>,
    trigger_publish: Option<bool>,
) -> Result<ScoutSyncResult, String> {
    CANCEL_FLAG.store(false, Ordering::SeqCst);
    let mut state = load_scout_state_inner().map_err(|e| e.to_string())?;
    let cfg = load_config_inner().unwrap_or_default();
    let history = load_history_inner();
    let base = state.settings.hvideo_url.trim().trim_end_matches('/').to_string();

    let mut hvideo_online = false;
    let mut active_hvideo_jobs = 0usize;
    let mut updated_candidates = 0usize;
    let mut auto_scheduled: Vec<String> = Vec::new();
    let mut logs: Vec<String> = Vec::new();
    let mut state_dirty = false;

    if let Ok(client) = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(5))
        .build()
    {
        if let Ok(resp) = client.get(format!("{base}/api/projects")).send().await {
            if resp.status().is_success() {
                hvideo_online = true;
                if let Ok(val) = resp.json::<Value>().await {
                    let mut by_pid: HashMap<i64, String> = HashMap::new();
                    let mut qa_review_pids: Vec<(i64, Vec<String>)> = Vec::new();
                    if let Some(arr) = val.get("projects").and_then(|x| x.as_array()) {
                        for p in arr {
                            let Some(pid) = p.get("id").and_then(|x| x.as_i64()) else {
                                continue;
                            };
                            let st = p
                                .get("status")
                                .and_then(|x| x.as_str())
                                .unwrap_or("")
                                .to_ascii_lowercase();
                            if is_hvideo_active_status(&st) {
                                active_hvideo_jobs += 1;
                            }
                            if st == "qa_needs_review" {
                                let auto_sched = p
                                    .get("publish_meta")
                                    .and_then(|m| m.get("auto_schedule"))
                                    .and_then(|x| x.as_bool())
                                    .unwrap_or(false);
                                if auto_sched {
                                    let raw_targets: Vec<String> = p
                                        .get("publish_meta")
                                        .and_then(|m| m.get("target_platforms"))
                                        .and_then(|x| x.as_array())
                                        .map(|a| {
                                            a.iter()
                                                .filter_map(|v| v.as_str().map(|s| s.trim().to_string()))
                                                .filter(|s| !s.is_empty())
                                                .collect()
                                        })
                                        .filter(|v: &Vec<String>| !v.is_empty())
                                        .unwrap_or_else(|| {
                                            vec!["tiktok".into(), "youtube".into(), "facebook".into()]
                                        });
                                    let camp_id = p
                                        .get("publish_meta")
                                        .and_then(|m| m.get("scout_campaign_id"))
                                        .and_then(|x| x.as_str())
                                        .unwrap_or("");
                                    let cand_id = p
                                        .get("publish_meta")
                                        .and_then(|m| m.get("scout_candidate_id"))
                                        .and_then(|x| x.as_str())
                                        .unwrap_or("");
                                    let src_url = p
                                        .get("source_url")
                                        .and_then(|x| x.as_str())
                                        .unwrap_or("");
                                    let src_plat = detect_source_platform(src_url, cand_id);
                                    let avoid_same =
                                        campaign_avoids_same_platform(&state.campaigns, camp_id);
                                    let targets =
                                        filter_target_platforms(&raw_targets, &src_plat, avoid_same);
                                    if !targets.is_empty() {
                                        qa_review_pids.push((pid, targets));
                                    }
                                }
                            }
                            by_pid.insert(pid, st);
                        }
                    }

                    for (pid, targets) in qa_review_pids {
                        let pub_url = format!("{base}/api/projects/{pid}/publish");
                        let pub_body = serde_json::json!({
                            "target_platforms": targets,
                            "scheduled_at": "",
                            "publish_now": true,
                        });
                        if let Ok(pr) = client.post(&pub_url).json(&pub_body).send().await {
                            if pr.status().is_success() {
                                by_pid.insert(pid, "published".into());
                                logs.push(format!("Tự động đóng gói Project #{pid} (qa_needs_review -> Outbox)."));
                            }
                        }
                    }

                    for cand in &mut state.candidates {
                        let Some(pid) = cand.hvideo_project_id else {
                            continue;
                        };
                        let Some(hst) = by_pid.get(&pid) else {
                            continue;
                        };
                        if matches!(cand.status.as_str(), "scheduled" | "published") {
                            continue;
                        }
                        let mapped = map_hvideo_status_to_candidate(hst.as_str());
                        if cand.status != mapped {
                            cand.status = mapped.to_string();
                            updated_candidates += 1;
                            state_dirty = true;
                        }
                    }
                }
            }
        }
    }

    if !hvideo_online {
        logs.push(format!("Hvideo Server ({base}) chưa online."));
    }

    let is_record_done = |status: &str| -> bool {
        matches!(status, "scheduled" | "published" | "draft_saved" | "preview_ready")
    };

    // Track already occupied scheduled_at slots so new auto-scheduled items stagger cleanly.
    let mut used_slots: std::collections::HashSet<String> = std::collections::HashSet::new();
    for per_proj in history.records.values() {
        for rec in per_proj.values() {
            if is_record_done(rec.status.as_str()) && !rec.scheduled_at.trim().is_empty() {
                used_slots.insert(rec.scheduled_at.trim().to_string());
            }
        }
    }

    let now_ms = unix_ms();
    let earliest_valid_slot = schedule_slots.iter().map(|s| s.trim()).find(|s| !s.is_empty());
    let outbox_items = publisher_scan_outbox().unwrap_or_default();
    let should_publish = trigger_publish.unwrap_or(state.settings.auto_pipeline_enabled);

    for item in outbox_items {
        if CANCEL_FLAG.load(Ordering::SeqCst) {
            logs.push("Đã tạm dừng đăng tự động theo yêu cầu.".into());
            break;
        }
        if !item.auto_schedule || !item.video_exists {
            continue;
        }
        let avoid_same = campaign_avoids_same_platform(&state.campaigns, &item.scout_campaign_id);
        let src_plat = detect_source_platform(&item.source_url, &item.scout_candidate_id);
        let effective_targets =
            filter_target_platforms(&item.target_platforms, &src_plat, avoid_same);
        if effective_targets.len() < item.target_platforms.len() && !src_plat.is_empty() {
            logs.push(format!(
                "Bỏ qua kênh '{src_plat}' cho {} (tránh đăng trùng nền tảng nguồn).",
                item.folder_name
            ));
        }
        if effective_targets.is_empty() {
            logs.push(format!(
                "Bỏ qua {}: tất cả kênh đích đều trùng nền tảng nguồn ({src_plat}).",
                item.folder_name
            ));
            continue;
        }

        let pending_platforms: Vec<String> = effective_targets
            .iter()
            .filter(|plat| match item.history.get(plat.as_str()) {
                None => true,
                Some(rec) => {
                    !is_record_done(rec.status.as_str())
                        && (rec.status == "cancelled"
                            || now_ms.saturating_sub(rec.updated_at_ms) >= 180_000)
                }
            })
            .cloned()
            .collect();

        let all_done = !effective_targets.is_empty()
            && effective_targets.iter().all(|plat| {
                item.history
                    .get(plat.as_str())
                    .map(|r| is_record_done(r.status.as_str()))
                    .unwrap_or(false)
            });

        if pending_platforms.is_empty() {
            for cand in &mut state.candidates {
                let matches_cand = (!item.scout_candidate_id.is_empty() && cand.id == item.scout_candidate_id)
                    || (item.project_id.is_some() && cand.hvideo_project_id == item.project_id);
                if matches_cand && !matches!(cand.status.as_str(), "scheduled" | "published") {
                    let target_status = if all_done {
                        let any_pub = item.history.values().any(|r| r.status == "published");
                        if any_pub { "published" } else { "scheduled" }
                    } else {
                        "ready_outbox"
                    };
                    if cand.status != target_status {
                        cand.status = target_status.to_string();
                        updated_candidates += 1;
                        state_dirty = true;
                    }
                }
            }
            continue;
        }

        if !should_publish {
            logs.push(format!(
                "Outbox {} chờ lên lịch ({})",
                item.folder_name,
                pending_platforms.join(", ")
            ));
            continue;
        }

        // Resolve NichePreset profile overrides if item.niche_id is set
        let mut profile_overrides: HashMap<String, String> = HashMap::new();
        if let Some(preset) = cfg.niche_presets.iter().find(|p| p.id == item.niche_id) {
            for plat in &pending_platforms {
                if let Some(pid) = preset
                    .platform_profiles
                    .get(plat)
                    .filter(|s| !s.trim().is_empty())
                    .or_else(|| cfg.platform_profiles.get(plat).filter(|s| !s.trim().is_empty()))
                    .or_else(|| preset.default_profile_id.as_ref().filter(|s| !s.trim().is_empty()))
                {
                    profile_overrides.insert(plat.clone(), pid.clone());
                }
            }
        }

        let item_slot = item.scheduled_at.trim();
        let chosen_slot = if !item_slot.is_empty()
            && !used_slots.contains(item_slot)
            && earliest_valid_slot.map(|e| item_slot >= e).unwrap_or(true)
        {
            item_slot.to_string()
        } else {
            schedule_slots
                .iter()
                .map(|s| s.trim())
                .find(|s| !s.is_empty() && !used_slots.contains(*s))
                .map(|s| s.to_string())
                .unwrap_or_default()
        };
        let publish_now = chosen_slot.is_empty();

        // Persist chosen slot onto publish_manifest.json before invoking publisher_run_job
        let manifest_path = PathBuf::from(&item.project_dir).join("publish_manifest.json");
        if let Ok(raw_m) = fs::read_to_string(&manifest_path) {
            if let Ok(mut mv) = serde_json::from_str::<Value>(&raw_m) {
                if let Some(obj) = mv.as_object_mut() {
                    obj.insert("scheduled_at".into(), Value::String(chosen_slot.clone()));
                    obj.insert("publish_now".into(), Value::Bool(publish_now));
                }
                if let Ok(pretty) = serde_json::to_string_pretty(&mv) {
                    let _ = fs::write(&manifest_path, pretty);
                }
            }
        }

        let req = RunPublishRequest {
            project_dir: item.project_dir.clone(),
            folder_name: item.folder_name.clone(),
            platforms: pending_platforms.clone(),
            mode: state.settings.auto_publish_mode.clone(),
            schedule: (!publish_now).then_some(chosen_slot.clone()),
            publish_now,
            profile_overrides,
            tiktok_sound: (!item.tiktok_sound.is_empty()).then_some(item.tiktok_sound.clone()),
            tiktok_sound_match: (!item.tiktok_sound_match.is_empty())
                .then_some(item.tiktok_sound_match.clone()),
            tiktok_sound_db: Some(item.tiktok_sound_db),
            youtube_visibility: (!item.youtube_visibility.is_empty())
                .then_some(item.youtube_visibility.clone()),
            youtube_channel_id: (!item.youtube_channel_id.is_empty())
                .then_some(item.youtube_channel_id.clone()),
            facebook_page_id: (!item.facebook_page_id.is_empty())
                .then_some(item.facebook_page_id.clone()),
            facebook_page_name: (!item.facebook_page_name.is_empty())
                .then_some(item.facebook_page_name.clone()),
            instagram_handle: (!item.instagram_handle.is_empty())
                .then_some(item.instagram_handle.clone()),
            threads_handle: (!item.threads_handle.is_empty())
                .then_some(item.threads_handle.clone()),
            hook_text: (!item.hook_text.is_empty()).then_some(item.hook_text.clone()),
            credit: (!item.credit.is_empty()).then_some(item.credit.clone()),
        };

        let log_line = format!(
            "Auto-Schedule {}: [{}] @ {}",
            item.folder_name,
            pending_platforms.join(", "),
            if chosen_slot.is_empty() { "Đăng ngay" } else { chosen_slot.as_str() }
        );
        emit_scout(
            &app,
            ScoutEventPayload {
                kind: "scout_log".into(),
                campaign_id: item.scout_campaign_id.clone(),
                platform: "publisher".into(),
                message: log_line.clone(),
                candidate_id: item.scout_candidate_id.clone(),
                project_id: item.project_id,
            },
        );
        logs.push(log_line);

        match publisher_run_job(app.clone(), req).await {
            Ok(recs) => {
                let mut merged_statuses: HashMap<String, String> = item
                    .history
                    .iter()
                    .map(|(k, v)| (k.clone(), v.status.clone()))
                    .collect();
                for r in &recs {
                    merged_statuses.insert(r.platform.clone(), r.status.clone());
                }
                let ok_any = recs.iter().any(|r| is_record_done(r.status.as_str()));
                if ok_any && !chosen_slot.is_empty() {
                    used_slots.insert(chosen_slot.clone());
                }
                if ok_any {
                    auto_scheduled.push(item.folder_name.clone());
                }
                let all_targets_ok = !item.target_platforms.is_empty()
                    && item
                        .target_platforms
                        .iter()
                        .all(|p| merged_statuses.get(p).map(|s| is_record_done(s.as_str())).unwrap_or(false));
                let pub_any = merged_statuses.values().any(|s| s == "published");

                for cand in &mut state.candidates {
                    let matches_cand = (!item.scout_candidate_id.is_empty() && cand.id == item.scout_candidate_id)
                        || (item.project_id.is_some() && cand.hvideo_project_id == item.project_id);
                    if matches_cand {
                        cand.status = if all_targets_ok {
                            if pub_any { "published" } else { "scheduled" }
                        } else {
                            "ready_outbox"
                        }
                        .to_string();
                        updated_candidates += 1;
                        state_dirty = true;
                    }
                }
            }
            Err(err) => {
                logs.push(format!("Lỗi Auto-Schedule {}: {err}", item.folder_name));
            }
        }
        if CANCEL_FLAG.load(Ordering::SeqCst) {
            logs.push("Đã tạm dừng đăng tự động theo yêu cầu.".into());
            break;
        }
    }

    if state_dirty {
        let _guard = scout_state_write_lock()
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        let mut latest_state = load_scout_state_inner().map_err(|e| e.to_string())?;
        let updates: HashMap<String, String> = state
            .candidates
            .into_iter()
            .map(|c| (c.id, c.status))
            .collect();
        for cand in &mut latest_state.candidates {
            if let Some(new_st) = updates.get(&cand.id) {
                cand.status = new_st.clone();
            }
        }
        save_scout_state_inner(&latest_state).map_err(|e| e.to_string())?;
    }

    Ok(ScoutSyncResult {
        hvideo_online,
        active_hvideo_jobs,
        updated_candidates,
        auto_scheduled,
        logs,
    })
}

fn job_sort_bucket(job: &HvideoJobSummary) -> u8 {
    if job.is_active {
        0
    } else if matches!(job.status.as_str(), "paused" | "qa_needs_review") {
        1
    } else {
        2
    }
}

#[tauri::command]
pub async fn hvideo_list_jobs() -> Result<HvideoJobsSnapshot, String> {
    let state = load_scout_state_inner().map_err(|e| e.to_string())?;
    let base = resolve_hvideo_base_url(&state.settings.hvideo_url);
    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_millis(2500))
        .build()
        .map_err(|e| e.to_string())?;

    let Ok(resp) = client.get(format!("{base}/api/projects")).send().await else {
        return Ok(HvideoJobsSnapshot {
            online: false,
            url: base,
            total_count: 0,
            active_count: 0,
            paused_count: 0,
            jobs: Vec::new(),
        });
    };
    if !resp.status().is_success() {
        return Ok(HvideoJobsSnapshot {
            online: false,
            url: base,
            total_count: 0,
            active_count: 0,
            paused_count: 0,
            jobs: Vec::new(),
        });
    }
    let val: Value = resp.json().await.unwrap_or(Value::Null);
    let arr = val
        .get("projects")
        .and_then(|x| x.as_array())
        .cloned()
        .unwrap_or_default();

    let total_count = arr.len();
    let mut active_count = 0usize;
    let mut paused_count = 0usize;
    let mut jobs: Vec<HvideoJobSummary> = Vec::with_capacity(total_count);

    for p in arr {
        let Some(id) = p.get("id").and_then(|x| x.as_i64()) else {
            continue;
        };
        let status = p
            .get("status")
            .and_then(|x| x.as_str())
            .unwrap_or("")
            .trim()
            .to_ascii_lowercase();
        let is_active = is_hvideo_active_status(&status);
        if is_active {
            active_count += 1;
        } else if status == "paused" {
            paused_count += 1;
        }
        let timing = p.get("timing");
        let meta = p.get("publish_meta");
        jobs.push(HvideoJobSummary {
            id,
            title: p
                .get("title")
                .and_then(|x| x.as_str())
                .unwrap_or("")
                .trim()
                .to_string(),
            status,
            current_stage: p.get("current_stage").and_then(|x| x.as_i64()).unwrap_or(0) as i32,
            progress_percent: p
                .get("progress_percent")
                .and_then(|x| x.as_i64())
                .unwrap_or(0) as i32,
            status_message: p
                .get("status_message")
                .and_then(|x| x.as_str())
                .unwrap_or("")
                .trim()
                .to_string(),
            error_message: p
                .get("error_message")
                .and_then(|x| x.as_str())
                .unwrap_or("")
                .trim()
                .to_string(),
            source_url: p
                .get("source_url")
                .and_then(|x| x.as_str())
                .unwrap_or("")
                .trim()
                .to_string(),
            scout_candidate_id: meta
                .and_then(|m| m.get("scout_candidate_id"))
                .and_then(|x| x.as_str())
                .unwrap_or("")
                .trim()
                .to_string(),
            scout_campaign_id: meta
                .and_then(|m| m.get("scout_campaign_id"))
                .and_then(|x| x.as_str())
                .unwrap_or("")
                .trim()
                .to_string(),
            elapsed_sec: timing.and_then(|t| t.get("elapsed_sec")).and_then(|x| x.as_f64()),
            eta_sec: timing.and_then(|t| t.get("eta_sec")).and_then(|x| x.as_f64()),
            updated_at: p
                .get("updated_at")
                .and_then(|x| x.as_str())
                .unwrap_or("")
                .trim()
                .to_string(),
            is_active,
        });
    }

    jobs.sort_by(|a, b| {
        job_sort_bucket(a)
            .cmp(&job_sort_bucket(b))
            .then_with(|| b.id.cmp(&a.id))
    });
    jobs.truncate(25);

    Ok(HvideoJobsSnapshot {
        online: true,
        url: base,
        total_count,
        active_count,
        paused_count,
        jobs,
    })
}

fn update_candidate_for_hvideo_project(
    project_id: i64,
    next_status: Option<&str>,
    clear_project_link: bool,
) -> Result<Option<ScoutState>, String> {
    let _guard = scout_state_write_lock()
        .lock()
        .unwrap_or_else(|e| e.into_inner());
    let mut state = load_scout_state_inner().map_err(|e| e.to_string())?;
    let mut dirty = false;
    for cand in &mut state.candidates {
        if cand.hvideo_project_id != Some(project_id) {
            continue;
        }
        if clear_project_link {
            cand.hvideo_project_id = None;
            dirty = true;
        }
        if let Some(st) = next_status {
            if !matches!(cand.status.as_str(), "scheduled" | "published") && cand.status != st {
                cand.status = st.to_string();
                dirty = true;
            }
        }
    }
    if dirty {
        save_scout_state_inner(&state).map_err(|e| e.to_string())?;
        Ok(Some(state))
    } else {
        Ok(None)
    }
}

#[tauri::command]
pub async fn hvideo_control_job(
    app: AppHandle,
    project_id: i64,
    action: String,
) -> Result<HvideoControlResult, String> {
    let act = action.trim().to_ascii_lowercase();
    let state = load_scout_state_inner().map_err(|e| e.to_string())?;
    let base = resolve_hvideo_base_url(&state.settings.hvideo_url);
    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(12))
        .build()
        .map_err(|e| e.to_string())?;

    let (pending, message, updated_state) = match act.as_str() {
        "pause" => {
            let resp = client
                .post(format!("{base}/api/projects/{project_id}/autopilot/pause"))
                .send()
                .await
                .map_err(|e| format!("Không kết nối được Hvideo Server: {e}"))?;
            if !resp.status().is_success() {
                let status = resp.status();
                let body = resp.text().await.unwrap_or_default();
                return Err(format!("Tạm dừng Project #{project_id} thất bại (HTTP {status}: {body})"));
            }
            let val: Value = resp.json().await.unwrap_or(Value::Null);
            let pending = val.get("pending").and_then(|x| x.as_bool()).unwrap_or(false);
            let updated_state = if !pending {
                update_candidate_for_hvideo_project(project_id, Some("paused"), false)?
            } else {
                None
            };
            let msg = if pending {
                format!("Đã yêu cầu tạm dừng Project #{project_id} (chờ xong trạm hiện tại)...")
            } else {
                format!("Đã tạm dừng Project #{project_id}.")
            };
            (pending, msg, updated_state)
        }
        "resume" => {
            // `from_stage: 1` lets Hvideo `resume_autopilot` infer checkpoint stage cleanly while `auto_publish: true` exports to Outbox.
            let resp = client
                .post(format!("{base}/api/projects/{project_id}/autopilot/resume"))
                .json(&serde_json::json!({ "auto_publish": true, "from_stage": 1 }))
                .send()
                .await
                .map_err(|e| format!("Không kết nối được Hvideo Server: {e}"))?;
            if !resp.status().is_success() {
                let status = resp.status();
                let body = resp.text().await.unwrap_or_default();
                return Err(format!("Tiếp tục Project #{project_id} thất bại (HTTP {status}: {body})"));
            }
            let updated_state = update_candidate_for_hvideo_project(project_id, Some("rendering"), false)?;
            (false, format!("Đã tiếp tục AutoPilot cho Project #{project_id}."), updated_state)
        }
        "delete" => {
            let _ = client
                .post(format!("{base}/api/projects/{project_id}/autopilot/pause"))
                .send()
                .await;
            tokio::time::sleep(std::time::Duration::from_millis(150)).await;
            let resp = client
                .delete(format!("{base}/api/projects/{project_id}"))
                .send()
                .await
                .map_err(|e| format!("Không kết nối được Hvideo Server: {e}"))?;
            if !resp.status().is_success() && resp.status() != reqwest::StatusCode::NOT_FOUND {
                let status = resp.status();
                let body = resp.text().await.unwrap_or_default();
                return Err(format!("Hủy/xóa Project #{project_id} thất bại (HTTP {status}: {body})"));
            }
            let updated_state = update_candidate_for_hvideo_project(project_id, Some("discovered"), true)?;
            (
                false,
                format!("Đã hủy & xóa Project #{project_id} khỏi Hvideo."),
                updated_state,
            )
        }
        "pause_all" => {
            let resp = client
                .get(format!("{base}/api/projects"))
                .send()
                .await
                .map_err(|e| format!("Không kết nối được Hvideo Server: {e}"))?;
            if !resp.status().is_success() {
                let status = resp.status();
                return Err(format!("Không lấy được danh sách Project Hvideo (HTTP {status})"));
            }
            let val: Value = resp.json().await.unwrap_or(Value::Null);
            let mut active_ids: Vec<i64> = Vec::new();
            if let Some(arr) = val.get("projects").and_then(|x| x.as_array()) {
                for p in arr {
                    let Some(pid) = p.get("id").and_then(|x| x.as_i64()) else {
                        continue;
                    };
                    let st = p.get("status").and_then(|x| x.as_str()).unwrap_or("");
                    if is_hvideo_active_status(st) {
                        active_ids.push(pid);
                    }
                }
            }
            let mut paused_now: HashSet<i64> = HashSet::new();
            let mut paused_count = 0usize;
            let mut any_pending = false;
            for pid in active_ids {
                if let Ok(pr) = client
                    .post(format!("{base}/api/projects/{pid}/autopilot/pause"))
                    .send()
                    .await
                {
                    if pr.status().is_success() {
                        paused_count += 1;
                        let pv: Value = pr.json().await.unwrap_or(Value::Null);
                        if pv.get("pending").and_then(|x| x.as_bool()).unwrap_or(false) {
                            any_pending = true;
                        } else {
                            paused_now.insert(pid);
                        }
                    }
                }
            }
            let updated_state = if !paused_now.is_empty() {
                let _guard = scout_state_write_lock()
                    .lock()
                    .unwrap_or_else(|e| e.into_inner());
                let mut st_now = load_scout_state_inner().map_err(|e| e.to_string())?;
                let mut dirty = false;
                for cand in &mut st_now.candidates {
                    if cand.hvideo_project_id.map(|id| paused_now.contains(&id)).unwrap_or(false)
                        && !matches!(cand.status.as_str(), "scheduled" | "published")
                    {
                        cand.status = "paused".to_string();
                        dirty = true;
                    }
                }
                if dirty {
                    save_scout_state_inner(&st_now).map_err(|e| e.to_string())?;
                    Some(st_now)
                } else {
                    None
                }
            } else {
                None
            };
            let msg = if paused_count == 0 {
                "Không có project Hvideo nào đang chạy để tạm dừng.".to_string()
            } else {
                format!("Đã gửi lệnh tạm dừng tới {paused_count} project Hvideo.")
            };
            (any_pending, msg, updated_state)
        }
        _ => return Err("Hành động Hvideo không hợp lệ.".into()),
    };

    emit_scout(
        &app,
        ScoutEventPayload {
            kind: "scout_log".into(),
            campaign_id: String::new(),
            platform: "hvideo".into(),
            message: message.clone(),
            candidate_id: String::new(),
            project_id: (project_id > 0).then_some(project_id),
        },
    );

    Ok(HvideoControlResult {
        ok: true,
        action: act,
        project_id,
        pending,
        message,
        state: updated_state,
    })
}

#[cfg(windows)]
fn is_safe_hvideo_pid_windows(pid: u32) -> bool {
    use std::os::windows::process::CommandExt;
    const CREATE_NO_WINDOW: u32 = 0x0800_0000;

    if let Ok(out) = std::process::Command::new("powershell")
        .args([
            "-NoProfile",
            "-Command",
            &format!("(Get-CimInstance Win32_Process -Filter \"ProcessId={pid}\").CommandLine"),
        ])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
    {
        let cmdline = String::from_utf8_lossy(&out.stdout).trim().to_ascii_lowercase();
        if !cmdline.is_empty() {
            if cmdline.contains("chrome.exe") || cmdline.contains("hbrowser.exe") {
                return false;
            }
            return cmdline.contains("uvicorn")
                || cmdline.contains("backend.main")
                || cmdline.contains("hvideo")
                || cmdline.contains("python");
        }
    }

    if let Ok(out) = std::process::Command::new("tasklist")
        .args(["/FI", &format!("PID eq {pid}"), "/FO", "CSV", "/NH"])
        .creation_flags(CREATE_NO_WINDOW)
        .output()
    {
        let row = String::from_utf8_lossy(&out.stdout).to_ascii_lowercase();
        return row.contains("python.exe")
            || row.contains("pythonw.exe")
            || row.contains("hvideo.exe");
    }

    false
}

#[tauri::command]
pub async fn hvideo_shutdown_server(app: AppHandle) -> Result<HvideoShutdownResult, String> {
    let state = load_scout_state_inner().map_err(|e| e.to_string())?;
    let base = resolve_hvideo_base_url(&state.settings.hvideo_url);

    let host_is_local = url::Url::parse(&base)
        .ok()
        .and_then(|u| u.host_str().map(|h| h.to_ascii_lowercase()))
        .map(|h| matches!(h.as_str(), "127.0.0.1" | "localhost" | "::1"))
        .unwrap_or(false);
    if !host_is_local {
        return Err(format!(
            "Không thể tắt từ xa Hvideo Server tại {base} (chỉ hỗ trợ tắt server local)."
        ));
    }

    let client = reqwest::Client::builder()
        .timeout(std::time::Duration::from_secs(2))
        .build()
        .map_err(|e| e.to_string())?;

    let Ok(health_resp) = client.get(format!("{base}/api/health")).send().await else {
        return Ok(HvideoShutdownResult {
            stopped: true,
            pid: None,
            message: "Hvideo Server đã tắt sẵn.".into(),
        });
    };
    if !health_resp.status().is_success() {
        return Ok(HvideoShutdownResult {
            stopped: true,
            pid: None,
            message: "Hvideo Server đã tắt sẵn.".into(),
        });
    }
    let health_val: Value = health_resp.json().await.unwrap_or(Value::Null);
    if health_val.get("service").and_then(|x| x.as_str()) != Some("hvideo") {
        return Err(format!(
            "Dịch vụ đang chạy tại {base} không phải Hvideo Server."
        ));
    }
    let pid_u32 = health_val
        .get("pid")
        .and_then(|x| x.as_u64())
        .and_then(|p| u32::try_from(p).ok());

    // Best-effort pause active projects so Hvideo saves clean checkpoints before exiting.
    let mut paused_pids: HashSet<i64> = HashSet::new();
    if let Ok(list_resp) = client.get(format!("{base}/api/projects")).send().await {
        if list_resp.status().is_success() {
            if let Ok(val) = list_resp.json::<Value>().await {
                if let Some(arr) = val.get("projects").and_then(|x| x.as_array()) {
                    for p in arr {
                        let Some(pid) = p.get("id").and_then(|x| x.as_i64()) else {
                            continue;
                        };
                        let st = p.get("status").and_then(|x| x.as_str()).unwrap_or("");
                        if is_hvideo_active_status(st) {
                            paused_pids.insert(pid);
                            let _ = client
                                .post(format!("{base}/api/projects/{pid}/autopilot/pause"))
                                .send()
                                .await;
                        }
                    }
                }
            }
        }
    }

    let _ = client
        .post(format!("{base}/api/system/prepare-shutdown"))
        .send()
        .await;

    let Some(pid) = pid_u32.filter(|&p| p > 4 && p != std::process::id()) else {
        return Err("Hvideo Server không trả về PID hợp lệ để tắt.".into());
    };

    #[cfg(windows)]
    {
        if !is_safe_hvideo_pid_windows(pid) {
            return Err(format!(
                "Từ chối tắt PID {pid} vì không xác minh được là tiến trình Hvideo Server."
            ));
        }
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        let out = std::process::Command::new("taskkill")
            .args(["/PID", &pid.to_string(), "/T", "/F"])
            .creation_flags(CREATE_NO_WINDOW)
            .output()
            .map_err(|e| format!("Không chạy được taskkill PID {pid}: {e}"))?;
        if !out.status.success() && check_hvideo_health_fast(&client, &base).await {
            let err_txt = String::from_utf8_lossy(&out.stderr).trim().to_string();
            return Err(format!("Không tắt được Hvideo Server PID {pid}: {err_txt}"));
        }
    }

    #[cfg(not(windows))]
    {
        let _ = std::process::Command::new("kill")
            .args(["-TERM", &pid.to_string()])
            .output();
    }

    let probe = reqwest::Client::builder()
        .timeout(std::time::Duration::from_millis(600))
        .build()
        .unwrap_or(client);
    let mut stopped = !check_hvideo_health_fast(&probe, &base).await;
    if !stopped {
        for _ in 0..18 {
            tokio::time::sleep(std::time::Duration::from_millis(250)).await;
            if !check_hvideo_health_fast(&probe, &base).await {
                stopped = true;
                break;
            }
        }
    }

    if !paused_pids.is_empty() {
        let _guard = scout_state_write_lock()
            .lock()
            .unwrap_or_else(|e| e.into_inner());
        if let Ok(mut latest) = load_scout_state_inner() {
            let mut dirty = false;
            for cand in &mut latest.candidates {
                if cand
                    .hvideo_project_id
                    .map(|id| paused_pids.contains(&id))
                    .unwrap_or(false)
                    && matches!(cand.status.as_str(), "rendering" | "queued_hvideo")
                {
                    cand.status = "paused".to_string();
                    dirty = true;
                }
            }
            if dirty {
                let _ = save_scout_state_inner(&latest);
            }
        }
    }

    let message = if stopped {
        format!("Đã tắt Hvideo Server ngầm (PID {pid}).")
    } else {
        format!("Đã gửi lệnh tắt Hvideo Server PID {pid}, vui lòng kiểm tra lại.")
    };
    emit_scout(
        &app,
        ScoutEventPayload {
            kind: "scout_log".into(),
            campaign_id: String::new(),
            platform: "hvideo".into(),
            message: message.clone(),
            candidate_id: String::new(),
            project_id: None,
        },
    );

    Ok(HvideoShutdownResult {
        stopped,
        pid: Some(pid),
        message,
    })
}

#[cfg(test)]
mod hvideo_dedupe_tests {
    use super::*;

    #[test]
    fn normalize_source_url_key_matches_equivalent_urls() {
        assert_eq!(
            normalize_source_url_key("https://youtu.be/dQw4w9WgXcQ?si=share123"),
            "youtube:dQw4w9WgXcQ"
        );
        assert_eq!(
            normalize_source_url_key("https://www.youtube.com/shorts/dQw4w9WgXcQ?feature=share"),
            "youtube:dQw4w9WgXcQ"
        );
        assert_eq!(
            normalize_source_url_key("https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=12s"),
            "youtube:dQw4w9WgXcQ"
        );
        assert_eq!(
            normalize_source_url_key(
                "https://www.tiktok.com/@gta6news/video/74001122334455?is_from_webapp=1&sender_device=pc"
            ),
            "tiktok:74001122334455"
        );
        assert_eq!(
            normalize_source_url_key("https://www.douyin.com/video/739988776655?previous_page=main"),
            "douyin:739988776655"
        );
        assert_eq!(
            normalize_source_url_key("https://www.bilibili.com/video/BV1xx411c7mD/?spm_id_from=333"),
            "bilibili:BV1xx411c7mD"
        );
    }
}

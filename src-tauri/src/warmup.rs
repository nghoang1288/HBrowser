//! Profile Warm-up & Niche Feed Browsing orchestrator (Plugin/Skill + Local LLM + IP-aware concurrency).

use anyhow::Result;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::PathBuf;
use std::sync::{Mutex, OnceLock};
use tauri::{AppHandle, Emitter};
use tokio::io::{AsyncBufReadExt, BufReader};

use crate::publisher::{
    append_niche_context_args, ensure_profile_cdp_opts, is_profile_busy_in_publisher,
    kill_pid_tree, load_config_inner, load_scout_state_inner, publisher_dir, resolve_engine_cli,
    resolve_python_bin, screenshots_dir, spawn_python_cmd, unix_ms,
};

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WarmupLlmSettings {
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default = "default_llm_provider")]
    pub provider: String,
    #[serde(default = "default_llm_base_url")]
    pub base_url: String,
    #[serde(default = "default_llm_model")]
    pub model: String,
    #[serde(default)]
    pub api_key: String,
    #[serde(default = "default_llm_timeout")]
    pub timeout_sec: f64,
    #[serde(default = "default_decision_mode")]
    pub decision_mode: String,
}

fn default_true() -> bool {
    true
}
fn default_llm_provider() -> String {
    "bonsai_local".to_string()
}
fn default_llm_base_url() -> String {
    "http://127.0.0.1:11435/v1".to_string()
}
fn default_llm_model() -> String {
    "default".to_string()
}
fn default_llm_timeout() -> f64 {
    15.0
}
fn default_decision_mode() -> String {
    "hybrid".to_string()
}

impl Default for WarmupLlmSettings {
    fn default() -> Self {
        Self {
            enabled: true,
            provider: default_llm_provider(),
            base_url: default_llm_base_url(),
            model: default_llm_model(),
            api_key: String::new(),
            timeout_sec: default_llm_timeout(),
            decision_mode: default_decision_mode(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WarmupSettings {
    #[serde(default = "default_per_ip")]
    pub max_concurrent_per_ip: usize,
    #[serde(default = "default_total_concurrent")]
    pub max_concurrent_total: usize,
    #[serde(default = "default_true")]
    pub background_minimized: bool,
    #[serde(default = "default_true")]
    pub auto_close_browser: bool,
    #[serde(default = "default_true")]
    pub auto_stop_bonsai_on_idle: bool,
    #[serde(default = "default_true")]
    pub auto_sync_channels_after_warmup: bool,
    #[serde(default)]
    pub auto_schedule_enabled: bool,
    #[serde(default = "default_quiet_start")]
    pub quiet_hours_start: u8,
    #[serde(default = "default_quiet_end")]
    pub quiet_hours_end: u8,
    #[serde(default)]
    pub disabled_skills: Vec<String>,
    #[serde(default)]
    pub llm: WarmupLlmSettings,
}

fn default_per_ip() -> usize {
    4
}
fn default_total_concurrent() -> usize {
    16
}
fn default_quiet_start() -> u8 {
    1
}
fn default_quiet_end() -> u8 {
    6
}

impl Default for WarmupSettings {
    fn default() -> Self {
        Self {
            max_concurrent_per_ip: default_per_ip(),
            max_concurrent_total: default_total_concurrent(),
            background_minimized: true,
            auto_close_browser: true,
            auto_stop_bonsai_on_idle: true,
            auto_sync_channels_after_warmup: true,
            auto_schedule_enabled: false,
            quiet_hours_start: default_quiet_start(),
            quiet_hours_end: default_quiet_end(),
            disabled_skills: Vec::new(),
            llm: WarmupLlmSettings::default(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct PlatformDayStat {
    #[serde(default)]
    pub viewed: u64,
    #[serde(default)]
    pub watched_videos: u64,
    #[serde(default)]
    pub matched: u64,
    #[serde(default)]
    pub liked: u64,
    #[serde(default)]
    pub skipped_ads: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WarmupPlan {
    #[serde(default)]
    pub id: String,
    pub name: String,
    pub profile_id: String,
    #[serde(default)]
    pub niche_preset_id: String,
    #[serde(default = "default_true")]
    pub enabled: bool,
    #[serde(default = "default_platforms")]
    pub platforms: Vec<String>,
    #[serde(default = "default_browse_mode")]
    pub browse_mode: String,
    #[serde(default)]
    pub include_keywords: Vec<String>,
    #[serde(default)]
    pub exclude_keywords: Vec<String>,
    #[serde(default)]
    pub seed_queries: Vec<String>,
    #[serde(default)]
    pub niche_description: String,
    #[serde(default = "default_min_dur")]
    pub min_duration_min: f64,
    #[serde(default = "default_max_dur")]
    pub max_duration_min: f64,
    #[serde(default = "default_min_watch")]
    pub min_watch_sec: f64,
    #[serde(default = "default_max_watch")]
    pub max_watch_sec: f64,
    #[serde(default = "default_max_likes")]
    pub max_likes_per_platform: u32,
    #[serde(default = "default_daily_likes")]
    pub daily_like_cap_per_platform: u32,
    #[serde(default = "default_like_prob")]
    pub like_probability: f64,
    #[serde(default = "default_min_score")]
    pub min_relevance_score: u32,
    #[serde(default = "default_interval_hours")]
    pub interval_hours: f64,
    #[serde(default = "default_true")]
    pub auto_learn_keywords: bool,
    #[serde(default = "default_max_new_kw")]
    pub max_new_keywords_per_run: usize,
    #[serde(default)]
    pub suggested_keywords: Vec<String>,
    #[serde(default)]
    pub last_run_ms: u64,
    #[serde(default)]
    pub last_status: String,
    #[serde(default)]
    pub last_message: String,
    #[serde(default)]
    pub stats_date: String,
    #[serde(default)]
    pub daily_stats: HashMap<String, PlatformDayStat>,
}

fn default_platforms() -> Vec<String> {
    vec![
        "facebook".into(),
        "instagram".into(),
        "tiktok".into(),
        "threads".into(),
    ]
}
fn default_browse_mode() -> String {
    "mixed".to_string()
}
fn default_min_dur() -> f64 {
    4.0
}
fn default_max_dur() -> f64 {
    7.0
}
fn default_min_watch() -> f64 {
    12.0
}
fn default_max_watch() -> f64 {
    45.0
}
fn default_max_likes() -> u32 {
    5
}
fn default_daily_likes() -> u32 {
    20
}
fn default_like_prob() -> f64 {
    0.65
}
fn default_min_score() -> u32 {
    60
}
fn default_interval_hours() -> f64 {
    8.0
}
fn default_max_new_kw() -> usize {
    2
}
fn default_idea_status() -> String {
    "new".to_string()
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WarmupIdea {
    #[serde(default)]
    pub id: String,
    #[serde(default)]
    pub plan_id: String,
    #[serde(default)]
    pub profile_id: String,
    #[serde(default)]
    pub platform: String,
    #[serde(default)]
    pub author: String,
    #[serde(default)]
    pub source_url: String,
    #[serde(default)]
    pub original_text: String,
    #[serde(default)]
    pub score: u32,
    #[serde(default)]
    pub hook: String,
    #[serde(default)]
    pub angle: String,
    #[serde(default)]
    pub new_keywords: Vec<String>,
    #[serde(default)]
    pub is_video: bool,
    #[serde(default)]
    pub video_duration_sec: f64,
    #[serde(default)]
    pub discovered_at_ms: u64,
    #[serde(default = "default_idea_status")]
    pub status: String,
    #[serde(default)]
    pub hvideo_project_id: Option<i64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WarmupRunRecord {
    pub id: String,
    pub plan_id: String,
    pub plan_name: String,
    pub profile_id: String,
    pub started_at_ms: u64,
    pub finished_at_ms: u64,
    pub dry_run: bool,
    pub status: String,
    pub viewed: u64,
    pub watched_videos: u64,
    pub matched: u64,
    pub liked: u64,
    pub llm_calls: u64,
    pub message: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct WarmupState {
    #[serde(default)]
    pub settings: WarmupSettings,
    #[serde(default)]
    pub plans: Vec<WarmupPlan>,
    #[serde(default)]
    pub recent_runs: Vec<WarmupRunRecord>,
    #[serde(default)]
    pub ideas: Vec<WarmupIdea>,
}

#[derive(Debug, Clone, Serialize)]
pub struct WarmupEventPayload {
    pub kind: String,
    pub plan_id: String,
    pub profile_id: String,
    pub platform: String,
    pub action: String,
    pub score: Option<u32>,
    pub viewed: Option<u64>,
    pub watched_videos: Option<u64>,
    pub matched: Option<u64>,
    pub liked: Option<u64>,
    pub message: String,
    pub screenshot: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct IpBucketUsage {
    pub bucket_key: String,
    pub label: String,
    pub running: usize,
    pub limit: usize,
}

#[derive(Debug, Clone, Serialize)]
pub struct WarmupConcurrencySnapshot {
    pub active_total: usize,
    pub max_total: usize,
    pub max_per_ip: usize,
    pub active_plan_ids: Vec<String>,
    pub buckets: Vec<IpBucketUsage>,
}

#[derive(Debug, Clone)]
struct ActiveSlotInfo {
    plan_id: String,
    profile_id: String,
    bucket_key: String,
    bucket_label: String,
}

fn warmup_state_lock() -> &'static Mutex<()> {
    static CELL: OnceLock<Mutex<()>> = OnceLock::new();
    CELL.get_or_init(|| Mutex::new(()))
}

fn active_slots() -> &'static Mutex<HashMap<String, ActiveSlotInfo>> {
    static CELL: OnceLock<Mutex<HashMap<String, ActiveSlotInfo>>> = OnceLock::new();
    CELL.get_or_init(|| Mutex::new(HashMap::new()))
}

fn active_warmup_pids() -> &'static Mutex<HashMap<String, Vec<u32>>> {
    static CELL: OnceLock<Mutex<HashMap<String, Vec<u32>>>> = OnceLock::new();
    CELL.get_or_init(|| Mutex::new(HashMap::new()))
}

fn cancelled_plans() -> &'static Mutex<HashSet<String>> {
    static CELL: OnceLock<Mutex<HashSet<String>>> = OnceLock::new();
    CELL.get_or_init(|| Mutex::new(HashSet::new()))
}

fn warmup_cancel_notify() -> &'static tokio::sync::Notify {
    static NOTIFY: OnceLock<tokio::sync::Notify> = OnceLock::new();
    NOTIFY.get_or_init(tokio::sync::Notify::new)
}

fn is_plan_cancelled(plan_id: &str) -> bool {
    cancelled_plans()
        .lock()
        .map(|s| s.contains(plan_id))
        .unwrap_or(false)
}

fn clear_plan_cancelled(plan_id: &str) {
    if let Ok(mut s) = cancelled_plans().lock() {
        s.remove(plan_id);
    }
}

async fn wait_for_plan_cancel(plan_id: &str) {
    loop {
        let notified = warmup_cancel_notify().notified();
        if is_plan_cancelled(plan_id) {
            return;
        }
        notified.await;
    }
}

fn register_warmup_pid(plan_id: &str, pid: u32) {
    if let Ok(mut map) = active_warmup_pids().lock() {
        map.entry(plan_id.to_string()).or_default().push(pid);
    }
}

fn unregister_warmup_pid(plan_id: &str, pid: u32) {
    if let Ok(mut map) = active_warmup_pids().lock() {
        if let Some(list) = map.get_mut(plan_id) {
            list.retain(|&p| p != pid);
            if list.is_empty() {
                map.remove(plan_id);
            }
        }
    }
}

fn resolve_profile_ip_bucket(profile_id: &str) -> (String, String) {
    if let Ok(stored) = crate::space::profile::load_raw(profile_id) {
        let bound = stored
            .meta
            .proxy_id
            .as_deref()
            .filter(|id| !id.trim().is_empty())
            .and_then(|id| crate::space::proxy::get(id).ok().flatten())
            .or(stored.meta.inline_proxy);
        if let Some(p) = bound {
            let host = p.host.trim().to_ascii_lowercase();
            let key = format!("proxy:{}:{}:{}", host, p.port, p.username.trim());
            let label = if p.name.trim().is_empty() {
                format!("Proxy {}:{}", p.host, p.port)
            } else {
                format!("Proxy {} ({}:{})", p.name.trim(), p.host, p.port)
            };
            return (key, label);
        }
    }
    ("direct:host".to_string(), "IP máy chủ (Direct)".to_string())
}

struct WarmupSlotGuard {
    plan_id: String,
}

impl Drop for WarmupSlotGuard {
    fn drop(&mut self) {
        if let Ok(mut map) = active_slots().lock() {
            map.remove(&self.plan_id);
        }
    }
}

fn try_acquire_slot(
    plan_id: &str,
    profile_id: &str,
    settings: &WarmupSettings,
) -> Result<WarmupSlotGuard, String> {
    if profile_id.trim().is_empty() {
        return Err("Plan chưa chọn Browser Profile.".into());
    }
    if is_profile_busy_in_publisher(profile_id) {
        return Err(format!(
            "Profile '{profile_id}' đang bận chạy Publisher hoặc AI Scout."
        ));
    }

    let (bucket_key, bucket_label) = resolve_profile_ip_bucket(profile_id);
    let max_per_ip = settings.max_concurrent_per_ip.clamp(1, 8);
    let max_total = settings.max_concurrent_total.clamp(1, 32);

    let mut map = active_slots()
        .lock()
        .map_err(|_| "Không khóa được hàng đợi song song.".to_string())?;

    if map.contains_key(plan_id) {
        return Err("Plan này đang chạy.".into());
    }
    if map.values().any(|s| s.profile_id == profile_id) {
        return Err(format!("Profile '{profile_id}' đang chạy một phiên nuôi khác."));
    }
    if map.len() >= max_total {
        return Err(format!(
            "Đã đạt trần tổng {max_total} profile chạy song song. Hãy đợi hoặc tăng giới hạn."
        ));
    }
    let same_ip_count = map.values().filter(|s| s.bucket_key == bucket_key).count();
    if same_ip_count >= max_per_ip {
        return Err(format!(
            "Nhóm {bucket_label} đã đạt tối đa {max_per_ip} profile chạy song song trên cùng 1 IP. Hãy đợi bớt hoặc gắn proxy khác cho profile."
        ));
    }

    map.insert(
        plan_id.to_string(),
        ActiveSlotInfo {
            plan_id: plan_id.to_string(),
            profile_id: profile_id.to_string(),
            bucket_key,
            bucket_label,
        },
    );
    Ok(WarmupSlotGuard {
        plan_id: plan_id.to_string(),
    })
}

fn warmup_state_path() -> Result<PathBuf> {
    Ok(publisher_dir()?.join("warmup_state.json"))
}

fn warmup_history_path() -> Result<PathBuf> {
    Ok(publisher_dir()?.join("warmup_history.json"))
}

fn load_warmup_state_inner() -> Result<WarmupState> {
    let path = warmup_state_path()?;
    if !path.is_file() {
        return Ok(WarmupState::default());
    }
    let body = fs::read_to_string(&path)?;
    Ok(serde_json::from_str(&body).unwrap_or_default())
}

fn save_warmup_state_inner(state: &WarmupState) -> Result<()> {
    let path = warmup_state_path()?;
    fs::write(&path, serde_json::to_string_pretty(state)?)?;
    Ok(())
}

fn emit_warmup(app: &AppHandle, payload: WarmupEventPayload) {
    let _ = app.emit("warmup:event", payload);
}

#[tauri::command]
pub fn warmup_get_state() -> Result<WarmupState, String> {
    load_warmup_state_inner().map_err(|e| e.to_string())
}

#[tauri::command]
pub fn warmup_get_concurrency() -> Result<WarmupConcurrencySnapshot, String> {
    let state = load_warmup_state_inner().unwrap_or_default();
    let max_per_ip = state.settings.max_concurrent_per_ip.clamp(1, 8);
    let max_total = state.settings.max_concurrent_total.clamp(1, 32);
    let map = active_slots()
        .lock()
        .map_err(|_| "Concurrency lock error".to_string())?;
    let mut grouped: HashMap<String, (String, usize)> = HashMap::new();
    let mut plan_ids = Vec::new();
    for slot in map.values() {
        plan_ids.push(slot.plan_id.clone());
        let entry = grouped
            .entry(slot.bucket_key.clone())
            .or_insert_with(|| (slot.bucket_label.clone(), 0));
        entry.1 += 1;
    }
    let buckets = grouped
        .into_iter()
        .map(|(bucket_key, (label, running))| IpBucketUsage {
            bucket_key,
            label,
            running,
            limit: max_per_ip,
        })
        .collect();
    Ok(WarmupConcurrencySnapshot {
        active_total: map.len(),
        max_total,
        max_per_ip,
        active_plan_ids: plan_ids,
        buckets,
    })
}

#[tauri::command]
pub fn warmup_save_settings(mut settings: WarmupSettings) -> Result<WarmupSettings, String> {
    settings.max_concurrent_per_ip = settings.max_concurrent_per_ip.clamp(1, 8);
    settings.max_concurrent_total = settings.max_concurrent_total.clamp(1, 32);
    settings.quiet_hours_start = settings.quiet_hours_start.min(23);
    settings.quiet_hours_end = settings.quiet_hours_end.min(23);
    let _guard = warmup_state_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut state = load_warmup_state_inner().map_err(|e| e.to_string())?;
    state.settings = settings.clone();
    save_warmup_state_inner(&state).map_err(|e| e.to_string())?;
    Ok(settings)
}

#[tauri::command]
pub fn warmup_save_plan(mut plan: WarmupPlan) -> Result<WarmupState, String> {
    plan.max_new_keywords_per_run = plan.max_new_keywords_per_run.min(5);
    let _guard = warmup_state_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut state = load_warmup_state_inner().map_err(|e| e.to_string())?;
    if plan.id.trim().is_empty() {
        plan.id = format!("wu-{}", uuid::Uuid::new_v4().simple());
    }
    if let Some(slot) = state.plans.iter_mut().find(|p| p.id == plan.id) {
        if plan.last_run_ms == 0 {
            plan.last_run_ms = slot.last_run_ms;
        }
        if plan.last_status.is_empty() {
            plan.last_status = slot.last_status.clone();
        }
        if plan.daily_stats.is_empty() {
            plan.daily_stats = slot.daily_stats.clone();
        }
        if plan.suggested_keywords.is_empty() && !slot.suggested_keywords.is_empty() {
            plan.suggested_keywords = slot.suggested_keywords.clone();
        }
        *slot = plan;
    } else {
        state.plans.push(plan);
    }
    save_warmup_state_inner(&state).map_err(|e| e.to_string())?;
    Ok(state)
}

#[tauri::command]
pub fn warmup_delete_plan(plan_id: String) -> Result<WarmupState, String> {
    let _guard = warmup_state_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut state = load_warmup_state_inner().map_err(|e| e.to_string())?;
    state.plans.retain(|p| p.id != plan_id);
    save_warmup_state_inner(&state).map_err(|e| e.to_string())?;
    Ok(state)
}

#[tauri::command]
pub fn warmup_open_skills_dir() -> Result<String, String> {
    let dir = publisher_dir().map_err(|e| e.to_string())?.join("warmup_skills");
    fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
    Ok(dir.to_string_lossy().into_owned())
}

fn parse_last_json_line<T: serde::de::DeserializeOwned>(text: &str) -> Result<T, String> {
    let trimmed = text.trim();
    if let Ok(val) = serde_json::from_str::<T>(trimmed) {
        return Ok(val);
    }
    for line in trimmed.lines().rev() {
        let s = line.trim();
        if s.is_empty() {
            continue;
        }
        if let Ok(val) = serde_json::from_str::<T>(s) {
            return Ok(val);
        }
    }
    Err(format!("Không parse được JSON phản hồi từ worker: {}", trimmed.chars().take(220).collect::<String>()))
}

#[tauri::command]
pub async fn warmup_list_skills() -> Result<Vec<Value>, String> {
    let state = load_warmup_state_inner().unwrap_or_default();
    let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
    let py_bin = resolve_python_bin(&cli_path);
    let disabled = state.settings.disabled_skills.join(",");
    let args = vec![
        "-u".to_string(),
        cli_path.to_string_lossy().into_owned(),
        "warmup-skills".to_string(),
        "--disabled-skills".to_string(),
        disabled,
    ];
    let child = spawn_python_cmd(&py_bin, &args).map_err(|e| e.to_string())?;
    let output = child.wait_with_output().await.map_err(|e| e.to_string())?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!("Không tải được danh sách skill: {stderr}"));
    }
    let text = String::from_utf8_lossy(&output.stdout);
    parse_last_json_line::<Vec<Value>>(&text)
}

#[tauri::command]
pub async fn warmup_test_llm(llm: WarmupLlmSettings) -> Result<Value, String> {
    let pdir = publisher_dir().map_err(|e| e.to_string())?;
    let llm_file = pdir.join("warmup_llm_probe.json");
    fs::write(
        &llm_file,
        serde_json::to_string_pretty(&llm).map_err(|e| e.to_string())?,
    )
    .map_err(|e| e.to_string())?;
    let scout_state = load_scout_state_inner().unwrap_or_default();
    let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
    let py_bin = resolve_python_bin(&cli_path);
    let args = vec![
        "-u".to_string(),
        cli_path.to_string_lossy().into_owned(),
        "warmup-llm-test".to_string(),
        "--llm-file".to_string(),
        llm_file.to_string_lossy().into_owned(),
        "--hvideo-url".to_string(),
        scout_state.settings.hvideo_url,
        "--hvideo-exe".to_string(),
        scout_state.settings.hvideo_exe_path,
    ];
    let child = spawn_python_cmd(&py_bin, &args).map_err(|e| e.to_string())?;
    let output = child.wait_with_output().await.map_err(|e| e.to_string())?;
    let stdout = String::from_utf8_lossy(&output.stdout);
    if let Ok(val) = parse_last_json_line::<Value>(&stdout) {
        return Ok(val);
    }
    let stderr = String::from_utf8_lossy(&output.stderr);
    Err(format!("Kiểm tra Local LLM thất bại: {stderr}"))
}

#[tauri::command]
pub async fn warmup_stop_local_llm() -> Result<Value, String> {
    let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
    let py_bin = resolve_python_bin(&cli_path);
    let args = vec![
        "-u".to_string(),
        cli_path.to_string_lossy().into_owned(),
        "warmup-llm-stop".to_string(),
    ];
    let child = spawn_python_cmd(&py_bin, &args).map_err(|e| e.to_string())?;
    let output = child.wait_with_output().await.map_err(|e| e.to_string())?;
    let stdout = String::from_utf8_lossy(&output.stdout);
    if let Ok(val) = serde_json::from_str::<Value>(stdout.trim()) {
        return Ok(val);
    }
    Ok(serde_json::json!({ "stopped": false, "message": "Đã gửi lệnh giải phóng VRAM tới HLLM." }))
}

#[tauri::command]
pub async fn warmup_autofill_niche(
    profile_id: String,
    niche_preset_id: Option<String>,
    niche_name: Option<String>,
) -> Result<Value, String> {
    let state = load_warmup_state_inner().unwrap_or_default();
    let cfg = load_config_inner().unwrap_or_default();
    let scout_state = load_scout_state_inner().unwrap_or_default();
    let pdir = publisher_dir().map_err(|e| e.to_string())?;

    let llm_file = pdir.join("warmup_llm_autofill.json");
    fs::write(
        &llm_file,
        serde_json::to_string_pretty(&state.settings.llm).map_err(|e| e.to_string())?,
    )
    .map_err(|e| e.to_string())?;

    let resolved_niche = niche_name
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string())
        .or_else(|| {
            niche_preset_id.as_deref().and_then(|nid| {
                cfg.niche_presets
                    .iter()
                    .find(|p| p.id == nid)
                    .map(|p| p.name.trim().to_string())
            })
        })
        .unwrap_or_default();

    let profile_name = crate::space::profile::list_all()
        .ok()
        .and_then(|list| list.into_iter().find(|m| m.id == profile_id))
        .map(|m| m.name.trim().to_string())
        .unwrap_or_default();

    let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
    let py_bin = resolve_python_bin(&cli_path);
    let mut args = vec![
        "-u".to_string(),
        cli_path.to_string_lossy().into_owned(),
        "warmup-autofill".to_string(),
        "--llm-file".to_string(),
        llm_file.to_string_lossy().into_owned(),
        "--hvideo-url".to_string(),
        scout_state.settings.hvideo_url,
        "--hvideo-exe".to_string(),
        scout_state.settings.hvideo_exe_path,
    ];
    append_niche_context_args(&mut args, &resolved_niche, &profile_name, &cfg);

    let child = spawn_python_cmd(&py_bin, &args).map_err(|e| e.to_string())?;
    let output = child.wait_with_output().await.map_err(|e| e.to_string())?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!("AI tự điền từ khóa thất bại: {stderr}"));
    }
    let text = String::from_utf8_lossy(&output.stdout);
    parse_last_json_line::<Value>(&text)
}

#[tauri::command]
pub async fn warmup_run_plan(
    app: AppHandle,
    plan_id: String,
    dry_run: Option<bool>,
    show_window: Option<bool>,
) -> Result<WarmupState, String> {
    clear_plan_cancelled(&plan_id);
    let state = load_warmup_state_inner().map_err(|e| e.to_string())?;
    let plan = state
        .plans
        .iter()
        .find(|p| p.id == plan_id)
        .cloned()
        .ok_or_else(|| format!("Không tìm thấy Warm-up Plan '{plan_id}'."))?;

    let _slot_guard = try_acquire_slot(&plan.id, &plan.profile_id, &state.settings)?;
    let started_ms = unix_ms();
    let is_dry = dry_run.unwrap_or(false);
    let show_win = show_window.unwrap_or(!state.settings.background_minimized);
    let was_already_running = crate::process::Tracker::shared().is_running(&plan.profile_id);

    emit_warmup(
        &app,
        WarmupEventPayload {
            kind: "warmup_log".into(),
            plan_id: plan.id.clone(),
            profile_id: plan.profile_id.clone(),
            platform: "cdp".into(),
            action: "start".into(),
            score: None,
            viewed: None,
            watched_videos: None,
            matched: None,
            liked: None,
            message: format!("Đang mở/kết nối CDP cho Profile {}...", plan.profile_id),
            screenshot: String::new(),
        },
    );

    let cdp_fut = ensure_profile_cdp_opts(&plan.profile_id, !show_win);
    tokio::pin!(cdp_fut);
    let cdp_url = tokio::select! {
        biased;
        _ = wait_for_plan_cancel(&plan.id) => {
            return Err("Đã dừng phiên nuôi Profile theo yêu cầu.".into());
        }
        res = &mut cdp_fut => res.map_err(|e| e.to_string())?,
    };

    if is_plan_cancelled(&plan.id) {
        return Err("Đã dừng phiên nuôi Profile theo yêu cầu.".into());
    }

    let pdir = publisher_dir().map_err(|e| e.to_string())?;
    let plan_file = pdir.join(format!("warmup_plan_{}.json", plan.id));
    let mut plan_json = serde_json::to_value(&plan).map_err(|e| e.to_string())?;
    if let Some(obj) = plan_json.as_object_mut() {
        obj.insert(
            "llm".into(),
            serde_json::to_value(&state.settings.llm).map_err(|e| e.to_string())?,
        );
    }
    fs::write(
        &plan_file,
        serde_json::to_string_pretty(&plan_json).map_err(|e| e.to_string())?,
    )
    .map_err(|e| e.to_string())?;

    let hist_path = warmup_history_path().map_err(|e| e.to_string())?;
    let shot_dir = screenshots_dir().map_err(|e| e.to_string())?;
    let pub_cfg = load_config_inner().unwrap_or_default();
    let scout_state = load_scout_state_inner().unwrap_or_default();
    let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
    let py_bin = resolve_python_bin(&cli_path);

    let warmup_account_file = if !is_dry && state.settings.auto_sync_channels_after_warmup && !crate::space::profile::is_protected(&plan.profile_id) {
        crate::space::profile::fetch(&plan.profile_id)
            .await
            .ok()
            .filter(|st| st.meta.lock.is_none())
            .and_then(|st| st.meta.account_info)
            .filter(|a| !a.channels.is_empty())
            .and_then(|acct| {
                let p = pdir.join(format!("warmup_account_{}.json", plan.id));
                let body = serde_json::to_string_pretty(&acct).ok()?;
                fs::write(&p, body).ok()?;
                Some(p)
            })
    } else {
        None
    };

    let mut args = vec![
        "-u".to_string(),
        cli_path.to_string_lossy().into_owned(),
        "warmup-run".to_string(),
        "--plan-file".to_string(),
        plan_file.to_string_lossy().into_owned(),
        "--cdp-url".to_string(),
        cdp_url,
        "--history-file".to_string(),
        hist_path.to_string_lossy().into_owned(),
        "--screenshot-dir".to_string(),
        shot_dir.to_string_lossy().into_owned(),
        "--hvideo-url".to_string(),
        scout_state.settings.hvideo_url,
        "--hvideo-exe".to_string(),
        scout_state.settings.hvideo_exe_path,
        "--disabled-skills".to_string(),
        state.settings.disabled_skills.join(","),
    ];
    if !pub_cfg.page_dir.trim().is_empty() {
        args.push("--page-dir".to_string());
        args.push(pub_cfg.page_dir);
    }
    if let Some(ref acct_path) = warmup_account_file {
        args.push("--account-file".to_string());
        args.push(acct_path.to_string_lossy().into_owned());
    }
    if is_dry {
        args.push("--dry-run".to_string());
    }
    if show_win {
        args.push("--show-window".to_string());
    }

    let mut child = spawn_python_cmd(&py_bin, &args).map_err(|e| e.to_string())?;
    let child_pid = child.id();
    if let Some(pid) = child_pid {
        register_warmup_pid(&plan.id, pid);
    }

    let stdout = child.stdout.take();
    let stderr = child.stderr.take();
    let mut summary_val: Option<Value> = None;

    if let Some(out) = stdout {
        let mut lines = BufReader::new(out).lines();
        loop {
            let next = tokio::select! {
                biased;
                _ = wait_for_plan_cancel(&plan.id) => {
                    if let Some(pid) = child_pid {
                        unregister_warmup_pid(&plan.id, pid);
                        kill_pid_tree(pid);
                    }
                    let _ = child.kill().await;
                    return Err("Đã dừng phiên nuôi Profile theo yêu cầu.".into());
                }
                res = lines.next_line() => res,
            };
            let Ok(Some(line)) = next else {
                break;
            };
            if let Ok(ev) = serde_json::from_str::<Value>(&line) {
                let kind = ev
                    .get("type")
                    .and_then(|x| x.as_str())
                    .unwrap_or("warmup_log")
                    .to_string();
                if kind == "warmup_summary" {
                    summary_val = Some(ev.clone());
                }
                emit_warmup(
                    &app,
                    WarmupEventPayload {
                        kind,
                        plan_id: plan.id.clone(),
                        profile_id: plan.profile_id.clone(),
                        platform: ev
                            .get("platform")
                            .and_then(|x| x.as_str())
                            .unwrap_or("warmup")
                            .to_string(),
                        action: ev
                            .get("action")
                            .and_then(|x| x.as_str())
                            .unwrap_or("")
                            .to_string(),
                        score: ev.get("score").and_then(|x| x.as_u64()).map(|n| n as u32),
                        viewed: ev.get("viewed").and_then(|x| x.as_u64()),
                        watched_videos: ev.get("watched_videos").and_then(|x| x.as_u64()),
                        matched: ev.get("matched").and_then(|x| x.as_u64()),
                        liked: ev.get("liked").and_then(|x| x.as_u64()),
                        message: ev
                            .get("message")
                            .and_then(|x| x.as_str())
                            .unwrap_or("")
                            .to_string(),
                        screenshot: ev
                            .get("screenshot")
                            .and_then(|x| x.as_str())
                            .unwrap_or("")
                            .to_string(),
                    },
                );
            }
        }
    }

    let mut stderr_buf = String::new();
    if let Some(err) = stderr {
        let mut lines = BufReader::new(err).lines();
        while let Ok(Some(line)) = lines.next_line().await {
            if !stderr_buf.is_empty() {
                stderr_buf.push('\n');
            }
            stderr_buf.push_str(&line);
        }
    }

    let status = tokio::select! {
        biased;
        _ = wait_for_plan_cancel(&plan.id) => {
            if let Some(pid) = child_pid {
                unregister_warmup_pid(&plan.id, pid);
                kill_pid_tree(pid);
            }
            let _ = child.kill().await;
            return Err("Đã dừng phiên nuôi Profile theo yêu cầu.".into());
        }
        res = child.wait() => res.map_err(|e| e.to_string())?,
    };
    if let Some(pid) = child_pid {
        unregister_warmup_pid(&plan.id, pid);
    }
    if let Some(ref acct_path) = warmup_account_file {
        let _ = fs::remove_file(acct_path);
    }

    if !status.success() && summary_val.is_none() {
        let detail = if !stderr_buf.trim().is_empty() {
            stderr_buf.trim().to_string()
        } else {
            format!("Worker thoát với mã lỗi {:?}", status.code())
        };
        return Err(detail);
    }

    // Merge run summary and today's stats from warmup_history.json into warmup_state.json.
    let hist_daily: HashMap<String, PlatformDayStat> = fs::read_to_string(&hist_path)
        .ok()
        .and_then(|raw| serde_json::from_str::<Value>(&raw).ok())
        .and_then(|val| {
            let daily_obj = val.get("daily")?.as_object()?;
            let mut latest_day: Option<&String> = None;
            for k in daily_obj.keys() {
                if latest_day.map(|m| k > m).unwrap_or(true) {
                    latest_day = Some(k);
                }
            }
            let day_map = daily_obj.get(latest_day?)?.as_object()?;
            let prefix = format!("{}:", plan.profile_id.to_ascii_lowercase());
            let mut out = HashMap::new();
            for (bucket, stats_val) in day_map {
                if let Some(plat) = bucket.strip_prefix(&prefix) {
                    if let Ok(parsed) = serde_json::from_value::<PlatformDayStat>(stats_val.clone()) {
                        out.insert(plat.to_string(), parsed);
                    }
                }
            }
            Some(out)
        })
        .unwrap_or_default();

    let sum = summary_val.unwrap_or_default();
    let run_status = sum
        .get("status")
        .and_then(|x| x.as_str())
        .unwrap_or("ok")
        .to_string();
    let run_msg = sum
        .get("message")
        .and_then(|x| x.as_str())
        .unwrap_or("Hoàn tất phiên nuôi Profile.")
        .to_string();
    let viewed = sum.get("viewed").and_then(|x| x.as_u64()).unwrap_or(0);
    let watched_videos = sum
        .get("watched_videos")
        .and_then(|x| x.as_u64())
        .unwrap_or(0);
    let matched = sum.get("matched").and_then(|x| x.as_u64()).unwrap_or(0);
    let liked = sum.get("liked").and_then(|x| x.as_u64()).unwrap_or(0);
    let llm_calls = sum.get("llm_calls").and_then(|x| x.as_u64()).unwrap_or(0);
    let discovered_keywords: Vec<String> = sum
        .get("discovered_keywords")
        .and_then(|x| x.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_str())
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty())
                .collect()
        })
        .unwrap_or_default();
    let captured_ideas: Vec<WarmupIdea> = sum
        .get("captured_ideas")
        .cloned()
        .and_then(|v| serde_json::from_value::<Vec<WarmupIdea>>(v).ok())
        .unwrap_or_default();

    let saved = {
        let _guard = warmup_state_lock().lock().unwrap_or_else(|e| e.into_inner());
        let mut fresh = load_warmup_state_inner().map_err(|e| e.to_string())?;
        if let Some(slot) = fresh.plans.iter_mut().find(|p| p.id == plan.id) {
            slot.last_run_ms = unix_ms();
            slot.last_status = run_status.clone();
            slot.last_message = run_msg.clone();
            if !hist_daily.is_empty() {
                slot.daily_stats = hist_daily;
            }
            if !discovered_keywords.is_empty() {
                let mut auto_added = 0usize;
                let auto_cap = if slot.auto_learn_keywords {
                    slot.max_new_keywords_per_run.min(5)
                } else {
                    0
                };
                for kw in &discovered_keywords {
                    let low = kw.to_ascii_lowercase();
                    let in_seeds = slot
                        .seed_queries
                        .iter()
                        .any(|s| s.trim().to_ascii_lowercase() == low);
                    if !in_seeds && auto_added < auto_cap {
                        slot.seed_queries.push(kw.clone());
                        auto_added += 1;
                    } else if !in_seeds {
                        let in_sug = slot
                            .suggested_keywords
                            .iter()
                            .any(|s| s.trim().to_ascii_lowercase() == low);
                        if !in_sug {
                            slot.suggested_keywords.insert(0, kw.clone());
                        }
                    }
                }
                if slot.seed_queries.len() > 12 {
                    let excess = slot.seed_queries.len() - 12;
                    slot.seed_queries.drain(0..excess);
                }
                slot.suggested_keywords.truncate(25);
            }
        }
        for idea in captured_ideas.into_iter().rev() {
            let norm_url = idea.source_url.trim().to_ascii_lowercase();
            let exists = fresh.ideas.iter().any(|cur| {
                (!idea.id.is_empty() && cur.id == idea.id)
                    || (!norm_url.is_empty()
                        && cur.source_url.trim().to_ascii_lowercase() == norm_url)
            });
            if !exists {
                fresh.ideas.insert(0, idea);
            }
        }
        fresh.ideas.truncate(200);
        fresh.recent_runs.insert(
            0,
            WarmupRunRecord {
                id: format!("wrun-{}", unix_ms()),
                plan_id: plan.id.clone(),
                plan_name: plan.name.clone(),
                profile_id: plan.profile_id.clone(),
                started_at_ms: started_ms,
                finished_at_ms: unix_ms(),
                dry_run: is_dry,
                status: run_status.clone(),
                viewed,
                watched_videos,
                matched,
                liked,
                llm_calls,
                message: run_msg,
            },
        );
        fresh.recent_runs.truncate(50);
        save_warmup_state_inner(&fresh).map_err(|e| e.to_string())?;
        fresh
    };

    let has_blocked = sum
        .get("blocked_platforms")
        .and_then(|x| x.as_array())
        .map(|arr| !arr.is_empty())
        .unwrap_or(false)
        || run_status == "blocked";

    let synced_count = sum
        .get("synced_channels_count")
        .and_then(|x| x.as_u64())
        .unwrap_or(0);
    if synced_count > 0 {
        if let Some(info_val) = sum.get("synced_account_info") {
            if let Ok(parsed_info) =
                serde_json::from_value::<crate::space::profile::ProfileAccountInfo>(info_val.clone())
            {
                if let Ok(t) = crate::space::window_ticket(None) {
                    if let Err(e) = crate::space::profile::set_account_info(
                        &t,
                        &plan.profile_id,
                        Some(parsed_info),
                        false,
                        true,
                    ) {
                        eprintln!("[launcher] warmup post-sync save failed: {e}");
                    } else {
                        crate::notify_store_changed("profiles");
                    }
                }
            }
        }
    }

    if saved.settings.auto_close_browser
        && !was_already_running
        && !has_blocked
        && !is_profile_busy_in_publisher(&plan.profile_id)
    {
        let _ = crate::process::Tracker::shared().kill(&plan.profile_id).await;
        emit_warmup(
            &app,
            WarmupEventPayload {
                kind: "warmup_log".into(),
                plan_id: plan.id.clone(),
                profile_id: plan.profile_id.clone(),
                platform: "cdp".into(),
                action: "close_browser".into(),
                score: None,
                viewed: None,
                watched_videos: None,
                matched: None,
                liked: None,
                message: "Đã tự đóng trình duyệt Profile sau khi nuôi xong để giải phóng RAM.".into(),
                screenshot: String::new(),
            },
        );
    }

    Ok(saved)
}

#[tauri::command]
pub fn warmup_apply_suggested_keyword(
    plan_id: String,
    keyword: String,
    target: String,
) -> Result<WarmupState, String> {
    let kw = keyword.trim().to_string();
    if kw.is_empty() {
        return Err("Từ khóa trống.".into());
    }
    let kw_low = kw.to_ascii_lowercase();
    let _guard = warmup_state_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut state = load_warmup_state_inner().map_err(|e| e.to_string())?;
    let slot = state
        .plans
        .iter_mut()
        .find(|p| p.id == plan_id)
        .ok_or_else(|| format!("Không tìm thấy Plan '{plan_id}'."))?;
    slot.suggested_keywords
        .retain(|k| k.trim().to_ascii_lowercase() != kw_low);
    match target.trim().to_ascii_lowercase().as_str() {
        "seed" => {
            if !slot
                .seed_queries
                .iter()
                .any(|k| k.trim().to_ascii_lowercase() == kw_low)
            {
                slot.seed_queries.push(kw);
                if slot.seed_queries.len() > 20 {
                    let excess = slot.seed_queries.len() - 20;
                    slot.seed_queries.drain(0..excess);
                }
            }
        }
        "include" => {
            if !slot
                .include_keywords
                .iter()
                .any(|k| k.trim().to_ascii_lowercase() == kw_low)
            {
                slot.include_keywords.push(kw);
                slot.include_keywords.truncate(50);
            }
        }
        _ => {}
    }
    save_warmup_state_inner(&state).map_err(|e| e.to_string())?;
    Ok(state)
}

#[tauri::command]
pub fn warmup_update_idea_status(idea_id: String, status: String) -> Result<WarmupState, String> {
    let st = match status.trim().to_ascii_lowercase().as_str() {
        "new" | "queued_hvideo" | "dismissed" => status.trim().to_ascii_lowercase(),
        _ => return Err("Trạng thái ý tưởng không hợp lệ.".into()),
    };
    let _guard = warmup_state_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut state = load_warmup_state_inner().map_err(|e| e.to_string())?;
    let idea = state
        .ideas
        .iter_mut()
        .find(|i| i.id == idea_id)
        .ok_or_else(|| format!("Không tìm thấy ý tưởng '{idea_id}'."))?;
    idea.status = st;
    save_warmup_state_inner(&state).map_err(|e| e.to_string())?;
    Ok(state)
}

#[tauri::command]
pub fn warmup_delete_idea(idea_id: String) -> Result<WarmupState, String> {
    let _guard = warmup_state_lock().lock().unwrap_or_else(|e| e.into_inner());
    let mut state = load_warmup_state_inner().map_err(|e| e.to_string())?;
    state.ideas.retain(|i| i.id != idea_id);
    save_warmup_state_inner(&state).map_err(|e| e.to_string())?;
    Ok(state)
}

#[tauri::command]
pub async fn warmup_push_idea_hvideo(idea_id: String) -> Result<Value, String> {
    let state = load_warmup_state_inner().map_err(|e| e.to_string())?;
    let idea = state
        .ideas
        .iter()
        .find(|i| i.id == idea_id)
        .cloned()
        .ok_or_else(|| format!("Không tìm thấy ý tưởng '{idea_id}'."))?;
    let plan = state.plans.iter().find(|p| p.id == idea.plan_id).cloned();

    let scout_state = load_scout_state_inner().unwrap_or_default();
    let target_lang = plan
        .as_ref()
        .and_then(|pl| {
            scout_state
                .campaigns
                .iter()
                .find(|c| {
                    (!pl.profile_id.is_empty() && c.profile_id == pl.profile_id)
                        || (!pl.niche_preset_id.is_empty() && c.niche_preset_id == pl.niche_preset_id)
                })
                .map(|c| c.target_lang.clone())
        })
        .unwrap_or_default();

    let pdir = publisher_dir().map_err(|e| e.to_string())?;
    let idea_file = pdir.join("warmup_idea_push.json");
    let plan_file = pdir.join("warmup_plan_push.json");
    fs::write(
        &idea_file,
        serde_json::to_string_pretty(&idea).map_err(|e| e.to_string())?,
    )
    .map_err(|e| e.to_string())?;
    if let Some(pl) = &plan {
        fs::write(
            &plan_file,
            serde_json::to_string_pretty(pl).map_err(|e| e.to_string())?,
        )
        .map_err(|e| e.to_string())?;
    }

    let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
    let py_bin = resolve_python_bin(&cli_path);
    let mut args = vec![
        "-u".to_string(),
        cli_path.to_string_lossy().into_owned(),
        "warmup-idea-push".to_string(),
        "--idea-file".to_string(),
        idea_file.to_string_lossy().into_owned(),
        "--hvideo-url".to_string(),
        scout_state.settings.hvideo_url,
        "--hvideo-exe".to_string(),
        scout_state.settings.hvideo_exe_path,
    ];
    if plan.is_some() {
        args.push("--plan-file".to_string());
        args.push(plan_file.to_string_lossy().into_owned());
    }
    if !target_lang.trim().is_empty() {
        args.push("--target-lang".to_string());
        args.push(target_lang);
    }

    let child = spawn_python_cmd(&py_bin, &args).map_err(|e| e.to_string())?;
    let output = child.wait_with_output().await.map_err(|e| e.to_string())?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        return Err(format!("Đẩy ý tưởng sang Hvideo thất bại: {stderr}"));
    }
    let stdout = String::from_utf8_lossy(&output.stdout);
    let push_res = parse_last_json_line::<Value>(&stdout)?;
    let proj_id = push_res.get("project_id").and_then(|v| v.as_i64());
    let dedup = push_res
        .get("deduplicated")
        .and_then(|v| v.as_bool())
        .unwrap_or(false);
    let msg = push_res
        .get("message")
        .and_then(|v| v.as_str())
        .unwrap_or("Đã đẩy ý tưởng sang Hvideo AutoPilot.")
        .to_string();

    let updated_state = {
        let _guard = warmup_state_lock().lock().unwrap_or_else(|e| e.into_inner());
        let mut fresh = load_warmup_state_inner().map_err(|e| e.to_string())?;
        if let Some(slot) = fresh.ideas.iter_mut().find(|i| i.id == idea_id) {
            slot.status = "queued_hvideo".to_string();
            slot.hvideo_project_id = proj_id;
        }
        save_warmup_state_inner(&fresh).map_err(|e| e.to_string())?;
        fresh
    };

    Ok(serde_json::json!({
        "ok": true,
        "project_id": proj_id,
        "deduplicated": dedup,
        "message": msg,
        "state": updated_state,
    }))
}

#[tauri::command]
pub fn warmup_cancel_run(app: AppHandle, plan_id: Option<String>) -> Result<(), String> {
    let target = plan_id
        .as_deref()
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(|s| s.to_string());

    if let Some(pid_key) = target {
        if let Ok(mut cancelled) = cancelled_plans().lock() {
            cancelled.insert(pid_key.clone());
        }
        let pids = active_warmup_pids()
            .lock()
            .ok()
            .and_then(|mut map| map.remove(&pid_key))
            .unwrap_or_default();
        for pid in pids {
            kill_pid_tree(pid);
        }
        emit_warmup(
            &app,
            WarmupEventPayload {
                kind: "warmup_log".into(),
                plan_id: pid_key,
                profile_id: String::new(),
                platform: "warmup".into(),
                action: "cancel".into(),
                score: None,
                viewed: None,
                watched_videos: None,
                matched: None,
                liked: None,
                message: "Đã gửi lệnh dừng phiên nuôi Profile...".into(),
                screenshot: String::new(),
            },
        );
    } else {
        let mut all_ids: Vec<String> = active_slots()
            .lock()
            .map(|m| m.keys().cloned().collect())
            .unwrap_or_default();
        let entries: Vec<(String, Vec<u32>)> = active_warmup_pids()
            .lock()
            .map(|mut m| m.drain().collect())
            .unwrap_or_default();
        for (k, _) in &entries {
            if !all_ids.contains(k) {
                all_ids.push(k.clone());
            }
        }
        if let Ok(mut cancelled) = cancelled_plans().lock() {
            for id in &all_ids {
                cancelled.insert(id.clone());
            }
        }
        for (_, pids) in entries {
            for pid in pids {
                kill_pid_tree(pid);
            }
        }
    }
    warmup_cancel_notify().notify_waiters();
    Ok(())
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChannelSyncResult {
    pub profile_id: String,
    pub profile_name: String,
    pub ok: bool,
    pub updated_count: usize,
    pub message: String,
    #[serde(default)]
    pub blocked: Vec<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChannelSyncProgressPayload {
    pub profile_id: String,
    pub profile_name: String,
    pub index: usize,
    pub total: usize,
    pub status: String,
    pub message: String,
}

fn resolve_profile_display_name(profile_id: &str) -> String {
    crate::space::profile::list_all()
        .ok()
        .and_then(|list| list.into_iter().find(|m| m.id == profile_id))
        .map(|m| m.name.trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| profile_id.to_string())
}

static ACTIVE_CHANNEL_SYNCS: OnceLock<Mutex<HashSet<String>>> = OnceLock::new();

fn active_channel_syncs() -> &'static Mutex<HashSet<String>> {
    ACTIVE_CHANNEL_SYNCS.get_or_init(|| Mutex::new(HashSet::new()))
}

struct ChannelSyncGuard(String);

impl ChannelSyncGuard {
    fn acquire(profile_id: &str) -> Option<Self> {
        let mut g = active_channel_syncs().lock().unwrap_or_else(|e| e.into_inner());
        if !g.insert(profile_id.to_string()) {
            return None;
        }
        Some(Self(profile_id.to_string()))
    }
}

impl Drop for ChannelSyncGuard {
    fn drop(&mut self) {
        if let Ok(mut g) = active_channel_syncs().lock() {
            g.remove(&self.0);
        }
    }
}

fn is_channel_sync_active(profile_id: &str) -> bool {
    active_channel_syncs()
        .lock()
        .map(|g| g.contains(profile_id))
        .unwrap_or(false)
}

async fn sync_single_profile_metrics(
    profile_id: &str,
    profile_name_hint: Option<&str>,
    force_snapshot: bool,
) -> Result<ChannelSyncResult, String> {
    let profile_name = profile_name_hint
        .map(str::trim)
        .filter(|s| !s.is_empty())
        .map(str::to_string)
        .unwrap_or_else(|| resolve_profile_display_name(profile_id));

    let Some(_sync_guard) = ChannelSyncGuard::acquire(profile_id) else {
        return Ok(ChannelSyncResult {
            profile_id: profile_id.to_string(),
            profile_name: profile_name.clone(),
            ok: false,
            updated_count: 0,
            message: format!("Profile “{profile_name}” đang được đồng bộ rồi."),
            blocked: Vec::new(),
        });
    };

    if crate::space::profile::is_protected(profile_id) {
        return Ok(ChannelSyncResult {
            profile_id: profile_id.to_string(),
            profile_name,
            ok: false,
            updated_count: 0,
            message: "Profile đang khóa mật khẩu, bỏ qua đồng bộ.".into(),
            blocked: Vec::new(),
        });
    }

    let stored = crate::space::profile::fetch(profile_id)
        .await
        .map_err(|e| e.to_string())?;
    if stored.meta.lock.is_some() {
        return Ok(ChannelSyncResult {
            profile_id: profile_id.to_string(),
            profile_name,
            ok: false,
            updated_count: 0,
            message: "Profile đang khóa mật khẩu, bỏ qua đồng bộ.".into(),
            blocked: Vec::new(),
        });
    }
    let Some(acct) = stored.meta.account_info.filter(|a| !a.channels.is_empty()) else {
        return Ok(ChannelSyncResult {
            profile_id: profile_id.to_string(),
            profile_name,
            ok: true,
            updated_count: 0,
            message: "Profile chưa gắn kênh MXH nào.".into(),
            blocked: Vec::new(),
        });
    };

    let was_already_running = crate::process::Tracker::shared().is_running(profile_id);
    let cdp_url = ensure_profile_cdp_opts(profile_id, true)
        .await
        .map_err(|e| e.to_string())?;

    let pdir = publisher_dir().map_err(|e| e.to_string())?;
    let sync_file = pdir.join(format!("channel_sync_{profile_id}.json"));
    let sync_body = serde_json::to_string_pretty(&acct).map_err(|e| e.to_string())?;
    fs::write(&sync_file, sync_body).map_err(|e| e.to_string())?;

    let cli_path = resolve_engine_cli().map_err(|e| e.to_string())?;
    let py_bin = resolve_python_bin(&cli_path);
    let args = vec![
        "-u".to_string(),
        cli_path.to_string_lossy().into_owned(),
        "channel-metrics-sync".to_string(),
        "--cdp-url".to_string(),
        cdp_url,
        "--account-file".to_string(),
        sync_file.to_string_lossy().into_owned(),
    ];

    let cmd_res = match spawn_python_cmd(&py_bin, &args) {
        Ok(child) => child.wait_with_output().await.map_err(|e| e.to_string()),
        Err(e) => Err(e.to_string()),
    };
    let _ = fs::remove_file(&sync_file);

    if !was_already_running && !is_profile_busy_in_publisher(profile_id) {
        let _ = crate::process::Tracker::shared().kill(profile_id).await;
    }

    let output = cmd_res?;
    let stdout = String::from_utf8_lossy(&output.stdout);
    let parsed = match parse_last_json_line::<Value>(&stdout) {
        Ok(v) => v,
        Err(err) => {
            let stderr = String::from_utf8_lossy(&output.stderr);
            let detail = stderr.trim();
            return Err(if detail.is_empty() { err } else { format!("{err}: {detail}") });
        }
    };

    let updated_count = parsed
        .get("updated_count")
        .and_then(|v| v.as_u64())
        .unwrap_or(0) as usize;
    let blocked: Vec<String> = parsed
        .get("blocked")
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|x| x.as_str())
                .map(|s| s.to_string())
                .collect()
        })
        .unwrap_or_default();

    if updated_count > 0 {
        if let Some(info_val) = parsed.get("account_info") {
            let info: crate::space::profile::ProfileAccountInfo =
                serde_json::from_value(info_val.clone()).map_err(|e| e.to_string())?;
            let t = crate::space::window_ticket(None).map_err(|e| e.to_string())?;
            crate::space::profile::set_account_info(
                &t,
                profile_id,
                Some(info),
                force_snapshot,
                true,
            )
            .map_err(|e| e.to_string())?;
            crate::notify_store_changed("profiles");
        }
    }

    let mut msg = if updated_count > 0 {
        format!("Đã cập nhật {updated_count} kênh cho “{profile_name}”.")
    } else {
        format!("Chưa lấy được số liệu mới cho “{profile_name}”.")
    };
    if !blocked.is_empty() {
        msg.push_str(&format!(" Bị chặn / cần đăng nhập: {}.", blocked.join(", ")));
    }

    Ok(ChannelSyncResult {
        profile_id: profile_id.to_string(),
        profile_name,
        ok: updated_count > 0 || blocked.is_empty(),
        updated_count,
        message: msg,
        blocked,
    })
}

#[tauri::command]
pub async fn channel_sync_profile(profile_id: String) -> Result<ChannelSyncResult, String> {
    sync_single_profile_metrics(&profile_id, None, true).await
}

#[tauri::command]
pub async fn channel_sync_all(
    app: AppHandle,
    profile_ids: Option<Vec<String>>,
) -> Result<Vec<ChannelSyncResult>, String> {
    use std::sync::atomic::{AtomicUsize, Ordering};
    use std::sync::Arc;
    use tokio::sync::Semaphore;

    let filter: Option<HashSet<String>> = profile_ids.map(|ids| ids.into_iter().collect());
    let targets: Vec<(String, String)> = crate::space::profile::list_all()
        .map_err(|e| e.to_string())?
        .into_iter()
        .filter(|m| !m.protected)
        .filter(|m| m.account_info.as_ref().is_some_and(|a| !a.channels.is_empty()))
        .filter(|m| filter.as_ref().is_none_or(|f| f.contains(&m.id)))
        .filter(|m| !is_channel_sync_active(&m.id))
        .map(|m| (m.id, m.name))
        .collect();

    let total = targets.len();
    if total == 0 {
        return Ok(Vec::new());
    }

    let sem = Arc::new(Semaphore::new(4));
    let completed = Arc::new(AtomicUsize::new(0));
    let mut set: tokio::task::JoinSet<ChannelSyncResult> = tokio::task::JoinSet::new();

    for (idx, (pid, pname)) in targets.into_iter().enumerate() {
        let app = app.clone();
        let sem = sem.clone();
        let completed = completed.clone();
        set.spawn(async move {
            let Ok(_permit) = sem.acquire_owned().await else {
                return ChannelSyncResult {
                    profile_id: pid,
                    profile_name: pname,
                    ok: false,
                    updated_count: 0,
                    message: "Đồng bộ bị hủy.".into(),
                    blocked: Vec::new(),
                };
            };
            let _ = app.emit(
                "channel-sync-progress",
                ChannelSyncProgressPayload {
                    profile_id: pid.clone(),
                    profile_name: pname.clone(),
                    index: idx + 1,
                    total,
                    status: "syncing".into(),
                    message: format!("Đang quét {pname}..."),
                },
            );

            let res = match sync_single_profile_metrics(&pid, Some(&pname), true).await {
                Ok(r) => r,
                Err(err) => ChannelSyncResult {
                    profile_id: pid.clone(),
                    profile_name: pname.clone(),
                    ok: false,
                    updated_count: 0,
                    message: format!("Lỗi đồng bộ “{pname}”: {err}"),
                    blocked: Vec::new(),
                },
            };

            let done = completed.fetch_add(1, Ordering::SeqCst) + 1;
            let _ = app.emit(
                "channel-sync-progress",
                ChannelSyncProgressPayload {
                    profile_id: res.profile_id.clone(),
                    profile_name: res.profile_name.clone(),
                    index: done,
                    total,
                    status: if res.ok { "done" } else { "error" }.into(),
                    message: res.message.clone(),
                },
            );
            res
        });
    }

    let mut results = Vec::with_capacity(total);
    while let Some(joined) = set.join_next().await {
        if let Ok(r) = joined {
            results.push(r);
        }
    }
    Ok(results)
}

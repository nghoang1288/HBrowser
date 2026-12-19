//! Windows Virtual Desktop helpers so newly launched browser profiles open on
//! the same virtual desktop as HBrowser's main window.

/// Platform-neutral identifier for a Windows Virtual Desktop GUID.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DesktopId {
    d1: u32,
    d2: u16,
    d3: u16,
    d4: [u8; 8],
}

impl DesktopId {
    #[cfg_attr(not(windows), allow(dead_code))]
    fn is_zero(self) -> bool {
        self.d1 == 0 && self.d2 == 0 && self.d3 == 0 && self.d4 == [0; 8]
    }
}

#[cfg(windows)]
impl From<windows_vdesk::core::GUID> for DesktopId {
    fn from(g: windows_vdesk::core::GUID) -> Self {
        Self {
            d1: g.data1,
            d2: g.data2,
            d3: g.data3,
            d4: g.data4,
        }
    }
}

#[cfg(windows)]
impl DesktopId {
    fn to_guid(self) -> windows_vdesk::core::GUID {
        windows_vdesk::core::GUID {
            data1: self.d1,
            data2: self.d2,
            data3: self.d3,
            data4: self.d4,
        }
    }
}

/// Summary of checking/moving top-level Chromium windows for one launched PID.
#[derive(Default, Debug)]
pub struct PlaceSummary {
    pub found: usize,
    pub on_target: usize,
    pub moved: usize,
    pub last_err: Option<String>,
}

#[cfg(windows)]
mod imp {
    use super::{DesktopId, PlaceSummary};
    use std::ffi::c_void;
    use std::sync::mpsc::{self, SyncSender};
    use std::sync::OnceLock;
    use std::time::Duration;
    use windows_vdesk::Win32::Foundation::HWND;

    const WORKER_TIMEOUT: Duration = Duration::from_millis(300);

    enum PlaceResult {
        AlreadyOnTarget,
        Moved,
        Err(String),
    }

    enum Cmd {
        CacheLauncher(usize),
        GetLauncher {
            hwnd: Option<usize>,
            reply: SyncSender<Option<DesktopId>>,
        },
        PlaceWindow {
            hwnd: usize,
            target: DesktopId,
            reply: SyncSender<PlaceResult>,
        },
    }

    fn hwnd_from_raw(raw: usize) -> HWND {
        HWND(raw as *mut c_void)
    }

    fn query_window_desktop(hwnd: HWND) -> Option<DesktopId> {
        let desktop = winvd::get_desktop_by_window(hwnd).ok()?;
        let guid = desktop.get_id().ok()?;
        let id = DesktopId::from(guid);
        (!id.is_zero()).then_some(id)
    }

    fn worker() -> Option<&'static SyncSender<Cmd>> {
        static TX: OnceLock<Option<SyncSender<Cmd>>> = OnceLock::new();
        TX.get_or_init(|| {
            let (tx, rx) = mpsc::sync_channel::<Cmd>(64);
            let spawned = std::thread::Builder::new()
                .name("hbrowser-vdesk".into())
                .spawn(move || {
                    let mut last_launcher_desktop: Option<DesktopId> = None;
                    while let Ok(cmd) = rx.recv() {
                        match cmd {
                            Cmd::CacheLauncher(raw) => {
                                let hwnd = hwnd_from_raw(raw);
                                if winvd::is_pinned_window(hwnd).unwrap_or(false) {
                                    last_launcher_desktop = None;
                                } else if let Some(id) = query_window_desktop(hwnd) {
                                    last_launcher_desktop = Some(id);
                                }
                            }
                            Cmd::GetLauncher { hwnd, reply } => {
                                let ans = match hwnd {
                                    Some(raw) => {
                                        let h = hwnd_from_raw(raw);
                                        if matches!(winvd::is_pinned_window(h), Ok(true)) {
                                            last_launcher_desktop = None;
                                            None
                                        } else if let Some(id) = query_window_desktop(h) {
                                            last_launcher_desktop = Some(id);
                                            Some(id)
                                        } else {
                                            last_launcher_desktop
                                        }
                                    }
                                    None => None,
                                };
                                let _ = reply.send(ans);
                            }
                            Cmd::PlaceWindow {
                                hwnd: raw,
                                target,
                                reply,
                            } => {
                                let hwnd = hwnd_from_raw(raw);
                                let res = if query_window_desktop(hwnd) == Some(target) {
                                    PlaceResult::AlreadyOnTarget
                                } else {
                                    match winvd::move_window_to_desktop(target.to_guid(), &hwnd) {
                                        Ok(()) => PlaceResult::Moved,
                                        Err(e) => PlaceResult::Err(format!("{e:?}")),
                                    }
                                };
                                let _ = reply.send(res);
                            }
                        }
                    }
                });
            spawned.ok().map(|_| tx)
        })
        .as_ref()
    }

    fn launcher_hwnd() -> Option<usize> {
        crate::main_window()
            .and_then(|w| w.hwnd().ok())
            .map(|h| h.0 as usize)
    }

    pub(crate) fn cache_launcher_desktop() {
        let Some(raw) = launcher_hwnd() else {
            return;
        };
        if let Some(tx) = worker() {
            let _ = tx.try_send(Cmd::CacheLauncher(raw));
        }
    }

    pub(crate) fn launcher_desktop() -> Option<DesktopId> {
        let tx = worker()?;
        let (reply_tx, reply_rx) = mpsc::sync_channel(1);
        tx.try_send(Cmd::GetLauncher {
            hwnd: launcher_hwnd(),
            reply: reply_tx,
        })
        .ok()?;
        reply_rx.recv_timeout(WORKER_TIMEOUT).ok().flatten()
    }

    pub(crate) fn place_windows_on_desktop(pid: u32, target: DesktopId) -> PlaceSummary {
        let hwnds = super::super::close::chrome_windows(pid);
        if hwnds.is_empty() {
            return PlaceSummary::default();
        }
        let Some(tx) = worker() else {
            return PlaceSummary {
                found: hwnds.len(),
                ..Default::default()
            };
        };
        let mut summary = PlaceSummary {
            found: hwnds.len(),
            ..Default::default()
        };
        for raw in hwnds {
            let (reply_tx, reply_rx) = mpsc::sync_channel(1);
            if tx
                .try_send(Cmd::PlaceWindow {
                    hwnd: raw,
                    target,
                    reply: reply_tx,
                })
                .is_err()
            {
                summary.last_err = Some("vdesk worker queue busy".into());
                continue;
            }
            match reply_rx.recv_timeout(WORKER_TIMEOUT) {
                Ok(PlaceResult::AlreadyOnTarget) => {
                    summary.on_target += 1;
                }
                Ok(PlaceResult::Moved) => {
                    summary.moved += 1;
                    summary.on_target += 1;
                }
                Ok(PlaceResult::Err(e)) => {
                    summary.last_err = Some(e);
                }
                Err(_) => {
                    summary.last_err = Some("vdesk worker reply timed out".into());
                }
            }
        }
        summary
    }
}

#[cfg(not(windows))]
mod imp {
    use super::{DesktopId, PlaceSummary};

    pub(crate) fn cache_launcher_desktop() {}

    pub(crate) fn launcher_desktop() -> Option<DesktopId> {
        None
    }

    pub(crate) fn place_windows_on_desktop(_pid: u32, _target: DesktopId) -> PlaceSummary {
        PlaceSummary::default()
    }
}

pub(crate) use imp::{cache_launcher_desktop, launcher_desktop, place_windows_on_desktop};

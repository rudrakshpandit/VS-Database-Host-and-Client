use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::PathBuf;
use std::process::Command;
use std::time::{Duration, Instant};

#[cfg(windows)]
use std::os::windows::process::CommandExt;

#[cfg(windows)]
const CREATE_NO_WINDOW: u32 = 0x08000000;

const PYTHON_PORT: u16 = 8768;

use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Mutex, OnceLock};
use tauri::{Emitter, Manager};

static LAUNCH_PDF_PATH: Mutex<Option<String>> = Mutex::new(None);

pub fn set_launch_pdf_path(path: String) {
    if let Ok(mut lock) = LAUNCH_PDF_PATH.lock() {
        *lock = Some(path);
    }
}

pub fn get_launch_pdf() -> Option<String> {
    LAUNCH_PDF_PATH.lock().ok().and_then(|guard| guard.clone())
}

pub fn detect_launch_pdf_from_args() {
    for arg in std::env::args().skip(1) {
        let clean = arg.trim_matches('"').trim_matches('\'').trim().to_string();
        if clean.to_lowercase().ends_with(".pdf") {
            let path = PathBuf::from(&clean);
            if path.is_file() {
                eprintln!("[Launch] PDF document detected on startup: {}", clean);
                set_launch_pdf_path(clean);
                break;
            }
        }
    }
}

static CLIENT_MODE: AtomicBool = AtomicBool::new(false);

pub fn is_client_mode_active() -> bool {
    CLIENT_MODE.load(Ordering::Relaxed)
}

pub fn detect_client_mode() {
    let mut is_client = std::env::args().any(|a| a == "--client-mode" || a == "-c" || a == "--client");
    if !is_client {
        if let Ok(v) = std::env::var("VS_CLIENT_MODE") {
            if v == "1" || v.eq_ignore_ascii_case("true") || v.eq_ignore_ascii_case("yes") {
                is_client = true;
            }
        }
    }
    if !is_client {
        if let Ok(exe) = std::env::current_exe() {
            if let Some(stem) = exe.file_stem() {
                let name = stem.to_string_lossy().to_lowercase();
                if name.contains("client") {
                    is_client = true;
                }
            }
            if let Some(parent) = exe.parent() {
                if let Some(parent_name) = parent.file_name() {
                    if parent_name.to_string_lossy().to_lowercase().contains("client") {
                        is_client = true;
                    }
                }
                if parent.join("client_mode.flag").exists() || parent.join("client_config.json").exists() {
                    is_client = true;
                }
            }
        }
    }
    if is_client {
        eprintln!("[Mode] Client Mode detected. Local backend sidecar and local DB disabled.");
        CLIENT_MODE.store(true, Ordering::Relaxed);
    } else {
        eprintln!("[Mode] Host Mode active. Local backend sidecar and authoritative DB enabled on port {}.", PYTHON_PORT);
    }
}

/// Check if the local Python server is healthy and responding on port 8767
pub fn is_python_server_healthy() -> bool {
    if is_client_mode_active() {
        return false;
    }
    let addr_str = format!("127.0.0.1:{}", PYTHON_PORT);
    let Ok(addr) = addr_str.parse::<SocketAddr>() else {
        return false;
    };

    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(600)) else {
        return false;
    };

    let _ = stream.set_read_timeout(Some(Duration::from_millis(1500)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(1500)));

    let request = format!(
        "GET /api/desktop/health HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nConnection: close\r\n\r\n",
        PYTHON_PORT
    );

    if stream.write_all(request.as_bytes()).is_err() {
        return false;
    }

    let mut buf = [0u8; 1024];
    if let Ok(n) = stream.read(&mut buf) {
        if n > 0 {
            let response = String::from_utf8_lossy(&buf[..n]);
            return response.contains("200 OK")
                || response.contains("HTTP/1.1 200")
                || response.contains("HTTP/1.0 200");
        }
    }

    false
}

static HANDSHAKE_TOKEN: OnceLock<String> = OnceLock::new();

pub fn get_handshake_token() -> &'static str {
    HANDSHAKE_TOKEN.get_or_init(|| {
        let now_ms = std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_millis();
        format!("vs-handshake-{}-{}", std::process::id(), now_ms)
    })
}

#[tauri::command]
fn get_desktop_handshake_token() -> String {
    get_handshake_token().to_string()
}

/// Send graceful shutdown signal to the local Python backend
pub fn send_desktop_shutdown() {
    if is_client_mode_active() {
        eprintln!("[Lifecycle] Client Mode active: skipping shutdown call.");
        return;
    }
    let addr_str = format!("127.0.0.1:{}", PYTHON_PORT);
    let Ok(addr) = addr_str.parse::<SocketAddr>() else {
        return;
    };

    if let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(1000)) {
        let _ = stream.set_write_timeout(Some(Duration::from_millis(1500)));
        let _ = stream.set_read_timeout(Some(Duration::from_millis(1500)));

        let body = r#"{"force": true}"#;
        let request = format!(
            "POST /api/desktop/shutdown HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nX-VS-Handshake-Token: {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
            PYTHON_PORT,
            get_handshake_token(),
            body.len(),
            body
        );

        let _ = stream.write_all(request.as_bytes());
        let mut buf = [0u8; 256];
        let _ = stream.read(&mut buf);
    }
}

/// Send UI detach signal so backend knows desktop window closed while keeping server alive for LAN clients (DEF-003)
pub fn send_desktop_detach() {
    if is_client_mode_active() {
        eprintln!("[Lifecycle] Client Mode active: skipping detach call.");
        return;
    }
    let addr_str = format!("127.0.0.1:{}", PYTHON_PORT);
    let Ok(addr) = addr_str.parse::<SocketAddr>() else {
        return;
    };

    if let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(1000)) {
        let _ = stream.set_write_timeout(Some(Duration::from_millis(1500)));
        let _ = stream.set_read_timeout(Some(Duration::from_millis(1500)));

        let body = r#"{"instance_id": "tauri-main-ui"}"#;
        let request = format!(
            "POST /api/desktop/ui-detach HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nX-VS-Handshake-Token: {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
            PYTHON_PORT,
            get_handshake_token(),
            body.len(),
            body
        );

        let _ = stream.write_all(request.as_bytes());
    }
}

/// Check lifecycle policy: whether backend can be terminated or must stay alive for LAN/companion
pub fn can_shutdown_backend() -> bool {
    if is_client_mode_active() {
        return false;
    }
    let addr_str = format!("127.0.0.1:{}", PYTHON_PORT);
    let Ok(addr) = addr_str.parse::<SocketAddr>() else {
        return true;
    };

    let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(600)) else {
        return true;
    };

    let _ = stream.set_read_timeout(Some(Duration::from_millis(1000)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(1000)));

    let request = format!(
        "GET /api/desktop/lifecycle-policy HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nX-VS-Handshake-Token: {}\r\nConnection: close\r\n\r\n",
        PYTHON_PORT,
        get_handshake_token()
    );

    if stream.write_all(request.as_bytes()).is_err() {
        return true;
    }

    let mut buf = [0u8; 1024];
    if let Ok(n) = stream.read(&mut buf) {
        let response = String::from_utf8_lossy(&buf[..n]);
        if response.contains("\"can_terminate\": false") || response.contains("\"can_terminate\":false") {
            return false;
        }
    }

    true
}

/// Locate standalone packaged sidecar executable across release, binaries, and migration directories (DEF-002)
fn locate_sidecar_binary() -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();

    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            candidates.push(parent.join("server_sidecar.exe"));
            candidates.push(parent.join("server_sidecar-x86_64-pc-windows-gnu.exe"));
            candidates.push(parent.join("binaries").join("server_sidecar-x86_64-pc-windows-gnu.exe"));
            if let Some(grandparent) = parent.parent() {
                candidates.push(grandparent.join("server_sidecar.exe"));
                candidates.push(grandparent.join("dist").join("server_sidecar.exe"));
            }
        }
    }

    if let Ok(cwd) = std::env::current_dir() {
        candidates.push(cwd.join("server_sidecar.exe"));
        candidates.push(cwd.join("dist").join("server_sidecar.exe"));
        candidates.push(cwd.join("binaries").join("server_sidecar-x86_64-pc-windows-gnu.exe"));
        candidates.push(cwd.join("src-tauri").join("binaries").join("server_sidecar-x86_64-pc-windows-gnu.exe"));
    }

    candidates.push(PathBuf::from(r"D:\AntiGravity Automation\VS Database 2.0 - Tauri Migration\server_sidecar.exe"));
    candidates.push(PathBuf::from(r"D:\AntiGravity Automation\VS Database 2.0 - Tauri Migration\dist\server_sidecar.exe"));
    candidates.push(PathBuf::from(r"D:\AntiGravity Automation\VS Database 2.0 - Tauri Migration\src-tauri\binaries\server_sidecar-x86_64-pc-windows-gnu.exe"));

    for candidate in candidates {
        if candidate.is_file() {
            return Some(candidate);
        }
    }

    None
}

/// Locate the server.py script file across common development and release paths
fn locate_server_script() -> Option<PathBuf> {
    let mut candidates: Vec<PathBuf> = Vec::new();

    if let Ok(cwd) = std::env::current_dir() {
        candidates.push(cwd.join("server.py"));
        if let Some(parent) = cwd.parent() {
            candidates.push(parent.join("server.py"));
        }
    }

    if let Ok(exe) = std::env::current_exe() {
        if let Some(parent) = exe.parent() {
            candidates.push(parent.join("server.py"));
            if let Some(grandparent) = parent.parent() {
                candidates.push(grandparent.join("server.py"));
                if let Some(great) = grandparent.parent() {
                    candidates.push(great.join("server.py"));
                }
            }
        }
    }

    // Direct migration folder fallback
    candidates.push(PathBuf::from(r"D:\AntiGravity Automation\VS Database 2.0 - Tauri Migration\server.py"));

    for candidate in candidates {
        if candidate.is_file() {
            return Some(candidate);
        }
    }

    None
}

/// Determine the best available Python executable
fn get_python_executable() -> Option<String> {
    let candidates = [
        "pythonw",
        "python",
        r"C:\Python314\pythonw.exe",
        r"C:\Python314\python.exe",
    ];

    for candidate in candidates {
        let mut cmd = Command::new(candidate);
        cmd.arg("--version");
        #[cfg(windows)]
        cmd.creation_flags(CREATE_NO_WINDOW);
        if let Ok(output) = cmd.output() {
            if output.status.success() {
                return Some(candidate.to_string());
            }
        }
    }

    None
}

/// Ensure Python background sidecar is running and wait for readiness
fn ensure_python_sidecar() -> Result<(), String> {
    if is_client_mode_active() {
        eprintln!("[Supervisor] Client Mode active: skipping local backend sidecar spawn.");
        return Ok(());
    }

    if is_python_server_healthy() {
        eprintln!("[Supervisor] Backend server already running on port {}", PYTHON_PORT);
        return Ok(());
    }

    // 1. Try launching standalone packaged sidecar first (DEF-002: no system Python required)
    if let Some(sidecar_bin) = locate_sidecar_binary() {
        let sidecar_dir = sidecar_bin
            .parent()
            .map(|p| p.to_path_buf())
            .unwrap_or_else(|| PathBuf::from("."));

        eprintln!("[Supervisor] Launching standalone sidecar: {:?} in {:?}", sidecar_bin, sidecar_dir);
        let mut cmd = Command::new(&sidecar_bin);
        cmd.arg("--host-mode");
        cmd.arg(format!("--port={}", PYTHON_PORT));
        cmd.arg(format!("--handshake-token={}", get_handshake_token()));
        cmd.current_dir(&sidecar_dir);
        #[cfg(windows)]
        cmd.creation_flags(CREATE_NO_WINDOW);

        if let Ok(_child) = cmd.spawn() {
            eprintln!("[Supervisor] Standalone sidecar spawned, waiting for health check...");
            let start = Instant::now();
            let timeout = Duration::from_secs(20);
            while start.elapsed() < timeout {
                if is_python_server_healthy() {
                    eprintln!("[Supervisor] Standalone sidecar is healthy on port {}", PYTHON_PORT);
                    return Ok(());
                }
                std::thread::sleep(Duration::from_millis(250));
            }
        }
    }

    // 2. Fallback to developer script with system Python
    if let Some(server_script) = locate_server_script() {
        let server_dir = server_script
            .parent()
            .map(|p| p.to_path_buf())
            .unwrap_or_else(|| PathBuf::from("."));

        if let Some(python_exe) = get_python_executable() {
            eprintln!(
                "[Supervisor] Spawning Python development script: {} {} in {:?}",
                python_exe,
                server_script.display(),
                server_dir
            );

            let mut cmd = Command::new(&python_exe);
            cmd.arg(&server_script);
            cmd.arg("--host-mode");
            cmd.arg(format!("--port={}", PYTHON_PORT));
            cmd.arg(format!("--handshake-token={}", get_handshake_token()));
            cmd.current_dir(&server_dir);
            #[cfg(windows)]
            cmd.creation_flags(CREATE_NO_WINDOW);

            if let Ok(_child) = cmd.spawn() {
                eprintln!("[Supervisor] Python script spawned, waiting for health check...");
                let start = Instant::now();
                let timeout = Duration::from_secs(15);
                while start.elapsed() < timeout {
                    if is_python_server_healthy() {
                        eprintln!("[Supervisor] Python server is ready and healthy on port {}", PYTHON_PORT);
                        return Ok(());
                    }
                    std::thread::sleep(Duration::from_millis(200));
                }
            }
        }
    }

    Err("Could not start Python backend via either standalone sidecar or system Python".to_string())
}

// Window control commands
#[tauri::command]
fn minimize_window(window: tauri::Window) -> Result<(), String> {
    window.minimize().map_err(|e| e.to_string())
}

#[tauri::command]
fn maximize_window(window: tauri::Window) -> Result<(), String> {
    if window.is_maximized().unwrap_or(false) {
        window.unmaximize().map_err(|e| e.to_string())
    } else {
        window.maximize().map_err(|e| e.to_string())
    }
}

#[tauri::command]
fn close_window(window: tauri::Window) -> Result<(), String> {
    window.close().map_err(|e| e.to_string())
}

#[tauri::command]
fn is_maximized(window: tauri::Window) -> Result<bool, String> {
    window.is_maximized().map_err(|e| e.to_string())
}

#[tauri::command]
fn start_drag(window: tauri::Window) -> Result<(), String> {
    window.start_dragging().map_err(|e| e.to_string())
}

#[tauri::command]
fn get_python_health() -> bool {
    is_python_server_healthy()
}

#[tauri::command]
fn get_launch_pdf_path() -> Option<String> {
    get_launch_pdf()
}

#[tauri::command]
fn open_vs_pdf(path: Option<String>) -> Result<bool, String> {
    let mut candidates: Vec<std::path::PathBuf> = vec![
        std::path::PathBuf::from("vs-pdf.exe"),
        std::path::PathBuf::from("pdfcraft.exe"),
    ];

    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join("vs-pdf.exe"));
            candidates.push(dir.join("pdfcraft.exe"));
            candidates.push(dir.join("VS PDF").join("vs-pdf.exe"));
            if let Some(parent) = dir.parent() {
                candidates.push(parent.join("VS PDF").join("target").join("release").join("pdfcraft.exe"));
                candidates.push(parent.join("VS PDF").join("target").join("debug").join("pdfcraft.exe"));
            }
        }
    }

    if let Ok(local_app_data) = std::env::var("LOCALAPPDATA") {
        let p = std::path::PathBuf::from(local_app_data).join("Programs").join("VS PDF");
        candidates.push(p.join("vs-pdf.exe"));
        candidates.push(p.join("pdfcraft.exe"));
    }

    candidates.push(std::path::PathBuf::from(r"C:\Program Files\VS PDF\vs-pdf.exe"));
    candidates.push(std::path::PathBuf::from(r"C:\Program Files\VS PDF\pdfcraft.exe"));
    candidates.push(std::path::PathBuf::from(r"C:\Program Files (x86)\VS PDF\vs-pdf.exe"));

    for c in &candidates {
        if c.is_file() {
            let mut cmd = std::process::Command::new(c);
            if let Some(ref p) = path {
                cmd.arg(p);
            }
            if cmd.spawn().is_ok() {
                eprintln!("[VS PDF] Launched: {:?}", c);
                return Ok(true);
            }
        }
    }

    if let Some(ref p) = path {
        if std::path::Path::new(p).exists() {
            #[cfg(windows)]
            {
                let _ = std::process::Command::new("cmd")
                    .args(["/c", "start", "", p])
                    .spawn();
                return Ok(true);
            }
        }
    }

    Err("VS PDF binary not found".to_string())
}

#[tauri::command]
fn get_app_mode() -> String {
    if is_client_mode_active() {
        "client".to_string()
    } else {
        "host".to_string()
    }
}

#[tauri::command]
fn is_client_mode() -> bool {
    is_client_mode_active()
}

#[tauri::command]
fn set_client_mode(enabled: bool) -> Result<bool, String> {
    CLIENT_MODE.store(enabled, Ordering::Relaxed);
    eprintln!("[Mode] App mode switched dynamically to: {}", if enabled { "client" } else { "host" });
    Ok(enabled)
}

fn get_autostart_command_string() -> Option<String> {
    if let Some(sidecar_bin) = locate_sidecar_binary() {
        return Some(format!("\"{}\" --host-mode --port={}", sidecar_bin.display(), PYTHON_PORT));
    }
    if let Some(server_script) = locate_server_script() {
        if let Some(python_exe) = get_python_executable() {
            let pythonw_exe = if python_exe.ends_with("python.exe") {
                let w = python_exe.replace("python.exe", "pythonw.exe");
                if std::path::Path::new(&w).exists() {
                    w
                } else {
                    python_exe
                }
            } else {
                python_exe
            };
            return Some(format!("\"{}\" \"{}\" --host-mode --port={}", pythonw_exe, server_script.display(), PYTHON_PORT));
        }
    }
    None
}

fn notify_backend_autostart(enabled: bool) {
    let addr_str = format!("127.0.0.1:{}", PYTHON_PORT);
    let Ok(addr) = addr_str.parse::<SocketAddr>() else {
        return;
    };
    if let Ok(mut stream) = TcpStream::connect_timeout(&addr, Duration::from_millis(500)) {
        let _ = stream.set_write_timeout(Some(Duration::from_millis(800)));
        let _ = stream.set_read_timeout(Some(Duration::from_millis(800)));
        let body = format!("{{\"enabled\": {}}}", enabled);
        let request = format!(
            "POST /api/system/autostart HTTP/1.1\r\nHost: 127.0.0.1:{}\r\nX-VS-Handshake-Token: {}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}",
            PYTHON_PORT,
            get_handshake_token(),
            body.len(),
            body
        );
        let _ = stream.write_all(request.as_bytes());
        let mut buf = [0u8; 256];
        let _ = stream.read(&mut buf);
    }
}

#[tauri::command]
fn is_autostart_enabled() -> Result<bool, String> {
    #[cfg(windows)]
    {
        let mut cmd = Command::new("reg");
        cmd.args(&[
            "query",
            r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
            "/v",
            "VSDatabaseHostServer",
        ]);
        cmd.creation_flags(CREATE_NO_WINDOW);

        match cmd.output() {
            Ok(output) => {
                if output.status.success() {
                    let out_str = String::from_utf8_lossy(&output.stdout);
                    Ok(out_str.contains("VSDatabaseHostServer"))
                } else {
                    Ok(false)
                }
            }
            Err(e) => Err(format!("Failed to query registry: {}", e)),
        }
    }
    #[cfg(not(windows))]
    {
        Ok(false)
    }
}

#[tauri::command]
fn enable_autostart_server() -> Result<bool, String> {
    #[cfg(windows)]
    {
        let cmd_str = get_autostart_command_string()
            .ok_or_else(|| "Could not determine host server startup command".to_string())?;

        let mut cmd = Command::new("reg");
        cmd.args(&[
            "add",
            r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
            "/v",
            "VSDatabaseHostServer",
            "/t",
            "REG_SZ",
            "/d",
            &cmd_str,
            "/f",
        ]);
        cmd.creation_flags(CREATE_NO_WINDOW);

        let status = cmd
            .status()
            .map_err(|e| format!("Failed to register autostart in Windows Registry: {}", e))?;

        if !status.success() {
            return Err("reg.exe returned non-zero exit code while adding autostart".to_string());
        }

        // Clean up legacy key if present
        let mut del_legacy = Command::new("reg");
        del_legacy.args(&[
            "delete",
            r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
            "/v",
            "VSDatabaseServer",
            "/f",
        ]);
        del_legacy.creation_flags(CREATE_NO_WINDOW);
        let _ = del_legacy.status();

        notify_backend_autostart(true);
        eprintln!("[Autostart] Host Server silent Windows autostart enabled: {}", cmd_str);
        Ok(true)
    }
    #[cfg(not(windows))]
    {
        Err("Autostart is only supported on Windows".to_string())
    }
}

#[tauri::command]
fn disable_autostart_server() -> Result<bool, String> {
    #[cfg(windows)]
    {
        let mut cmd = Command::new("reg");
        cmd.args(&[
            "delete",
            r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
            "/v",
            "VSDatabaseHostServer",
            "/f",
        ]);
        cmd.creation_flags(CREATE_NO_WINDOW);

        let status = cmd
            .status()
            .map_err(|e| format!("Failed to remove autostart entry: {}", e))?;

        // Also ensure legacy key removed
        let mut del_legacy = Command::new("reg");
        del_legacy.args(&[
            "delete",
            r"HKCU\Software\Microsoft\Windows\CurrentVersion\Run",
            "/v",
            "VSDatabaseServer",
            "/f",
        ]);
        del_legacy.creation_flags(CREATE_NO_WINDOW);
        let _ = del_legacy.status();

        notify_backend_autostart(false);
        eprintln!("[Autostart] Host Server silent Windows autostart disabled");
        Ok(!status.success() || true)
    }
    #[cfg(not(windows))]
    {
        Err("Autostart is only supported on Windows".to_string())
    }
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    detect_client_mode();
    detect_launch_pdf_from_args();
    let mut builder = tauri::Builder::default();

    // Single-instance plugin with PDF argument forwarding
    builder = builder.plugin(tauri_plugin_single_instance::init(|app, args, _cwd| {
        let mut found_pdf: Option<String> = None;
        for arg in args.into_iter().skip(1) {
            let clean = arg.trim_matches('"').trim_matches('\'').trim().to_string();
            if clean.to_lowercase().ends_with(".pdf") {
                let path = PathBuf::from(&clean);
                if path.is_file() {
                    found_pdf = Some(clean);
                    break;
                }
            }
        }

        if let Some(pdf) = found_pdf {
            eprintln!("[SingleInstance] PDF opened via secondary instance: {}", pdf);
            set_launch_pdf_path(pdf.clone());
            let _ = app.emit("open-pdf-file", &pdf);
            if let Some(window) = app.get_webview_window("main") {
                let js = format!(
                    "if (typeof window.openPdfFilePathInStudio === 'function') {{ window.openPdfFilePathInStudio({:?}); }} else if (typeof window.TauriBridge !== 'undefined' && typeof window.TauriBridge.handlePdfLaunch === 'function') {{ window.TauriBridge.handlePdfLaunch({:?}); }}",
                    pdf, pdf
                );
                let _ = window.eval(&js);
            }
        }

        if let Some(window) = app.get_webview_window("main") {
            let _ = window.show();
            let _ = window.unminimize();
            let _ = window.set_focus();
        }
    }));

    // Opener & Dialog plugins
    builder = builder.plugin(tauri_plugin_opener::init());
    builder = builder.plugin(tauri_plugin_dialog::init());

    // Window controls, health commands, client mode, autostart, launch PDF, and handshake token
    builder = builder.invoke_handler(tauri::generate_handler![
        minimize_window,
        maximize_window,
        close_window,
        is_maximized,
        start_drag,
        get_python_health,
        get_launch_pdf_path,
        open_vs_pdf,
        get_desktop_handshake_token,
        get_app_mode,
        is_client_mode,
        set_client_mode,
        enable_autostart_server,
        disable_autostart_server,
        is_autostart_enabled
    ]);

    // Setup lifecycle: supervisor spawn & health check
    builder = builder.setup(|app| {
        if let Some(window) = app.get_webview_window("main") {
            let _ = window.set_decorations(false);
            let _ = window.show();
            let _ = window.unminimize();
            let _ = window.set_focus();

            if let Some(ref pdf) = get_launch_pdf() {
                let js = format!("window.__VS_LAUNCH_PDF__ = {:?};", pdf);
                let _ = window.eval(&js);
                let _ = app.emit("open-pdf-file", pdf);
            }
        }
        std::thread::spawn(|| {
            if let Err(e) = ensure_python_sidecar() {
                eprintln!("[Supervisor Error] {}", e);
            }
        });
        Ok(())
    });

    // Window close event hook for lifecycle decoupling (DEF-003)
    builder = builder.on_window_event(|_window, event| {
        if let tauri::WindowEvent::CloseRequested { .. } = event {
            std::thread::spawn(|| {
                let autostart = is_autostart_enabled().unwrap_or(false);
                if can_shutdown_backend() && !autostart {
                    eprintln!("[Lifecycle] No active LAN clients, LAN mode, or autostart. Shutting down backend...");
                    send_desktop_shutdown();
                } else {
                    eprintln!("[Lifecycle] Autostart, LAN mode, or LAN clients active. Detaching UI while preserving server...");
                    send_desktop_detach();
                }
            });
        }
    });

    let app = builder
        .build(tauri::generate_context!())
        .expect("error while building tauri application");

    app.run(|_app_handle, event| {
        if let tauri::RunEvent::ExitRequested { .. } = event {
            std::thread::spawn(|| {
                let autostart = is_autostart_enabled().unwrap_or(false);
                if can_shutdown_backend() && !autostart {
                    eprintln!("[Lifecycle] App exit requested, ensuring backend shutdown...");
                    send_desktop_shutdown();
                } else {
                    eprintln!("[Lifecycle] App exit with autostart/LAN mode active, server retained.");
                    send_desktop_detach();
                }
            });
        }
    });
}

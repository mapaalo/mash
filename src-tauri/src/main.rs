#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::fs::{create_dir_all, File};
use std::net::TcpStream;
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::Duration;
use tauri::{Manager, RunEvent};

const ROOT: &str = env!("MASH_ROOT");
const ADDR: &str = "127.0.0.1:47821";

struct Engine(Mutex<Option<Child>>);

fn engine_up() -> bool {
    TcpStream::connect_timeout(&ADDR.parse().unwrap(), Duration::from_millis(300)).is_ok()
}

fn start_engine() -> Option<Child> {
    if engine_up() {
        return None; // an engine is already running; use it
    }
    let home = std::env::var("HOME").unwrap_or_default();
    let dir = format!("{home}/Library/Application Support/Mash");
    let _ = create_dir_all(&dir);
    let log = File::create(format!("{dir}/engine.log")).ok();
    let mut cmd = Command::new(format!("{ROOT}/.venv/bin/python"));
    cmd.arg(format!("{ROOT}/engine/server.py"))
        .env("PATH", "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin")
        .stdin(Stdio::null())
        .stdout(Stdio::null());
    match log {
        Some(f) => cmd.stderr(f),
        None => cmd.stderr(Stdio::null()),
    };
    cmd.spawn().ok()
}

fn main() {
    let app = tauri::Builder::default()
        .setup(|app| {
            app.manage(Engine(Mutex::new(start_engine())));
            let window = app.get_webview_window("main").unwrap();
            std::thread::spawn(move || {
                for _ in 0..600 {
                    if engine_up() {
                        let _ = window.navigate("http://127.0.0.1:47821/".parse().unwrap());
                        return;
                    }
                    std::thread::sleep(Duration::from_millis(200));
                }
                let _ = window.eval("document.body.textContent = 'The audio engine did not start. See ~/Library/Application Support/Mash/engine.log'");
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building Mash");

    app.run(|handle, event| {
        if let RunEvent::Exit = event {
            if let Some(mut child) = handle.state::<Engine>().0.lock().unwrap().take() {
                let _ = child.kill();
            }
        }
    });
}

fn main() {
    // Tauri builds every async command's future on the main thread. Windows gives that thread
    // 1 MB (macOS and Linux 8 MB), and 2.1.7's launch outgrew it: the same 8 MB here.
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        match std::env::var("CARGO_CFG_TARGET_ENV").as_deref() {
            Ok("msvc") => println!("cargo:rustc-link-arg-bins=/STACK:8388608"),
            Ok("gnu") => println!("cargo:rustc-link-arg-bins=-Wl,--stack,8388608"),
            _ => {}
        }
    }
    tauri_build::build()
}

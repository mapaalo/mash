fn main() {
    // The app runs the Python engine from this project folder.
    let root = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    println!("cargo:rustc-env=MASH_ROOT={}", root.display());
    tauri_build::build()
}

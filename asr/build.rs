// libopus собирается из официального архива xiph.org отдельно; путь к libopus.a — OPUS_LIB_DIR.
fn main() {
    println!("cargo:rerun-if-env-changed=OPUS_LIB_DIR");
    println!("cargo:rustc-link-search=native={}", std::env::var("OPUS_LIB_DIR").expect("OPUS_LIB_DIR"));
    println!("cargo:rustc-link-lib=static=opus");
}

//! Entry point of the MS-DOS version, called by `main` in dos.c.

use std::ffi::{c_char, CString};
use std::sync::Mutex;

use log::{LevelFilter, Log, Metadata, Record};

#[repr(C)]
struct CFile {
    _private: [u8; 0],
}

extern "C" {
    fn fopen(name: *const c_char, mode: *const c_char) -> *mut CFile;
    fn fputs(text: *const c_char, file: *mut CFile) -> i32;
    fn fclose(file: *mut CFile) -> i32;
    fn puts(text: *const c_char) -> i32;
    fn drs_shutdown();
    /// 1 = errors only, up to 3 = everything of interest.
    static drs_log_level: i32;
}

/// Appends to DRS.LOG, reopening it for each line so that nothing is lost in a crash.
struct FileLogger(Mutex<bool>);

impl Log for FileLogger {
    fn enabled(&self, metadata: &Metadata) -> bool {
        metadata.level() <= log::max_level()
    }

    fn log(&self, record: &Record) {
        if !self.enabled(record.metadata()) {
            return;
        }
        let Ok(mut started) = self.0.lock() else { return };
        let line = format!("{} [{}] {}\n", record.level(), record.target(), record.args());
        let Ok(line) = CString::new(line.replace('\0', "?")) else { return };
        let mode = if std::mem::replace(&mut *started, true) { c"a" } else { c"w" };
        unsafe {
            let file = fopen(c"DRS.LOG".as_ptr(), mode.as_ptr());
            if !file.is_null() {
                fputs(line.as_ptr(), file);
                fclose(file);
            }
        }
    }

    fn flush(&self) {}
}

static LOGGER: FileLogger = FileLogger(Mutex::new(false));

#[no_mangle]
pub extern "C" fn drs_main() -> i32 {
    let _ = log::set_logger(&LOGGER);
    // Every line is written to disk right away, so the normal program only logs errors.
    log::set_max_level(if unsafe { drs_log_level } >= 3 { LevelFilter::Info } else { LevelFilter::Error });

    std::panic::set_hook(Box::new(|info| {
        unsafe { drs_shutdown() };
        log::error!("{}", info);
        let message = CString::new(format!("Cave Story crashed. {}", info)).unwrap_or_default();
        unsafe { puts(message.as_ptr()) };
        std::process::exit(1);
    }));

    let result = doukutsu_rs::game::init(doukutsu_rs::game::LaunchOptions::default());
    unsafe { drs_shutdown() };
    if let Err(e) = result {
        log::error!("Startup failed: {}", e);
        let message = CString::new(format!("Cave Story could not start.\n{}", e)).unwrap_or_default();
        unsafe { puts(message.as_ptr()) };
        return 1;
    }
    0
}

/// Integer to float conversions the linker expects from the compiler's runtime. The object converter drops their
/// public names, so they are provided here.
mod runtime {
    fn magnitude(v: u128) -> f64 {
        (v >> 64) as u64 as f64 * 18446744073709551616.0 + v as u64 as f64
    }

    #[no_mangle]
    extern "C" fn __floattidf(v: i128) -> f64 {
        let m = magnitude(v.unsigned_abs());
        if v < 0 {
            -m
        } else {
            m
        }
    }

    #[no_mangle]
    extern "C" fn __floattisf(v: i128) -> f32 {
        __floattidf(v) as f32
    }
}

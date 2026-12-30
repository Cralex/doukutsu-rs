#!/usr/bin/env python3
"""Teach the toolchain's private copy of Rust's std about the `msdos` target (DJGPP libc).

Usage: patch-std.py <path to library/std/src/sys>. Safe to run repeatedly.
"""
import pathlib
import sys

SYS = pathlib.Path(sys.argv[1])
MARK = SYS / ".msdos-patched"

NEW_FILES = {
    "alloc/msdos.rs": '''use crate::alloc::Layout;

unsafe extern "C" {
    fn malloc(size: usize) -> *mut u8;
    #[link_name = "realloc"]
    fn c_realloc(ptr: *mut u8, size: usize) -> *mut u8;
    fn free(ptr: *mut u8);
    /// Reports the problem and ends the program.
    fn drs_out_of_memory(size: usize) -> !;
}

/// What DJGPP's malloc guarantees. Its memalign fails unless malloc happens to return an aligned block, so bigger
/// alignments are made here: the block gets padding, and malloc's pointer is kept just before the aligned address.
const MIN_ALIGN: usize = 8;

fn check(ptr: *mut u8, size: usize) -> *mut u8 {
    if ptr.is_null() {
        unsafe { drs_out_of_memory(size) }
    }
    ptr
}

pub unsafe fn alloc(layout: Layout) -> *mut u8 {
    let (size, align) = (layout.size(), layout.align());
    unsafe {
        if align <= MIN_ALIGN {
            return check(malloc(size), size);
        }
        let block = check(malloc(size + align), size);
        // Blocks are at least 8 byte aligned, so there are always 8 or more bytes in front.
        let ptr = block.add(align - (block as usize & (align - 1)));
        ptr.cast::<*mut u8>().sub(1).write(block);
        ptr
    }
}

pub unsafe fn dealloc(ptr: *mut u8, layout: Layout) {
    unsafe { free(if layout.align() <= MIN_ALIGN { ptr } else { ptr.cast::<*mut u8>().sub(1).read() }) }
}

pub unsafe fn realloc(ptr: *mut u8, layout: Layout, new_size: usize) -> *mut u8 {
    unsafe {
        if layout.align() <= MIN_ALIGN {
            check(c_realloc(ptr, new_size), new_size)
        } else {
            super::realloc_fallback(ptr, layout, new_size)
        }
    }
}
''',
    "time/msdos.rs": '''use core::num::niche_types::Nanoseconds;

use crate::time::{Duration, Instant};

unsafe extern "C" {
    /// Microseconds since startup, provided by the program's C runtime glue.
    fn drs_micros() -> u64;
    fn time(out: *mut u32) -> u32;
}

pub fn now() -> Instant {
    let micros = unsafe { drs_micros() };
    let secs = (micros / 1_000_000) as i64;
    let nanos = Nanoseconds::new(1000 * (micros % 1_000_000) as u32).unwrap();
    Instant { secs, nanos }
}

#[derive(Copy, Clone, PartialEq, Eq, PartialOrd, Ord, Debug, Hash)]
pub struct SystemTime(Duration);

pub const UNIX_EPOCH: SystemTime = SystemTime(Duration::from_secs(0));

impl SystemTime {
    pub const MAX: SystemTime = SystemTime(Duration::MAX);
    pub const MIN: SystemTime = SystemTime(Duration::ZERO);

    pub fn now() -> SystemTime {
        SystemTime(Duration::from_secs(unsafe { time(crate::ptr::null_mut()) } as u64))
    }

    pub fn sub_time(&self, other: &SystemTime) -> Result<Duration, Duration> {
        self.0.checked_sub(other.0).ok_or_else(|| other.0 - self.0)
    }

    pub fn checked_add_duration(&self, other: &Duration) -> Option<SystemTime> {
        Some(SystemTime(self.0.checked_add(*other)?))
    }

    pub fn checked_sub_duration(&self, other: &Duration) -> Option<SystemTime> {
        Some(SystemTime(self.0.checked_sub(*other)?))
    }
}
''',
    "thread/msdos.rs": '''use crate::time::{Duration, Instant};

unsafe extern "C" {
    fn drs_yield();
}

pub fn yield_now() {
    unsafe { drs_yield() }
}

pub fn sleep(dur: Duration) {
    let start = Instant::now();
    while start.elapsed() < dur {
        yield_now();
    }
}
''',
}


def replace(path, old, new, count=1):
    file = SYS / path
    text = file.read_text()
    if old not in text:
        sys.exit(f"{path}: expected text not found, this Rust version needs an updated patch:\n{old}")
    file.write_text(text.replace(old, new, count))


if MARK.exists():
    print("std is already patched for msdos")
    sys.exit(0)

for name, text in NEW_FILES.items():
    (SYS / name).write_text(text)

arm = '    target_os = "{0}" => {{\n        mod {0};\n        use {0} as imp;\n    }}\n'
replace("alloc/mod.rs", arm.format("zkvm"), arm.format("msdos") + arm.format("zkvm"))
replace("alloc/mod.rs", 'any(target_os = "hermit", target_os = "solid_asp3"', 'any(target_os = "msdos", target_os = "hermit", target_os = "solid_asp3"')
replace("time/mod.rs", arm.format("windows"), arm.format("msdos") + arm.format("windows"))
replace("io/error/mod.rs", 'any(target_os = "vexos",', 'any(target_os = "msdos", target_os = "vexos",')
replace("thread_local/mod.rs", '        target_os = "zkvm",\n', '        target_os = "zkvm",\n        target_os = "msdos",\n')
replace("thread_local/mod.rs", '            target_os = "zkvm",\n', '            target_os = "zkvm",\n            target_os = "msdos",\n')
replace("random/mod.rs", '        target_os = "xous",\n        target_os = "vexos",', '        target_os = "msdos",\n        target_os = "xous",\n        target_os = "vexos",')
replace("random/mod.rs", '    target_os = "xous",\n    target_os = "vexos",', '    target_os = "msdos",\n    target_os = "xous",\n    target_os = "vexos",')
replace("exit.rs", '        target_os = "windows" => unsafe { crate::sys::pal::c::ExitProcess',
        '        target_os = "msdos" => {\n            unsafe extern "C" {\n                fn exit(code: i32) -> !;\n            }\n            unsafe { exit(code) }\n        }\n'
        '        target_os = "windows" => unsafe { crate::sys::pal::c::ExitProcess')
replace("thread/mod.rs", '    target_os = "xous" => {\n        mod xous;',
        '    target_os = "msdos" => {\n        mod msdos;\n        pub use msdos::{sleep, yield_now};\n\n        #[expect(dead_code)]\n        mod unsupported;\n'
        '        pub use unsupported::{DEFAULT_MIN_STACK_SIZE, Thread, available_parallelism, current_os_id, set_name};\n    }\n'
        '    target_os = "xous" => {\n        mod xous;')
MARK.touch()
print("patched std for msdos")

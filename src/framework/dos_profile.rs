//! Counts CPU cycles per part of a frame, for the `dos-profile` feature. Reported by the test mode in `drsdos/src/dos.c`.

#[derive(Clone, Copy)]
#[allow(unused)]
pub enum Part {
    Idle,
    Audio,
    Tick,
    Draw,
    Clear,
    Fill,
    BlitFast,
    BlitSlow,
    Present,
}

#[cfg(feature = "dos-profile")]
mod imp {
    use super::Part;

    #[repr(C)]
    #[derive(Clone, Copy)]
    pub struct Counter {
        cycles: u64,
        calls: u32,
        pad: u32,
    }

    #[no_mangle]
    static mut drs_profile: [Counter; 16] = [Counter { cycles: 0, calls: 0, pad: 0 }; 16];
    static mut CURRENT: usize = 0;
    static mut SINCE: u64 = 0;

    fn switch(part: usize) -> usize {
        unsafe {
            let now = core::arch::x86::_rdtsc();
            drs_profile[CURRENT].cycles += now.wrapping_sub(SINCE);
            SINCE = now;
            std::mem::replace(&mut *(&raw mut CURRENT), part)
        }
    }

    /// Attributes the time until it is dropped to one part, except for scopes inside it.
    pub struct Scope(usize);

    impl Scope {
        pub fn new(part: Part) -> Self {
            unsafe { drs_profile[part as usize].calls += 1 };
            Scope(switch(part as usize))
        }
    }

    impl Drop for Scope {
        fn drop(&mut self) {
            switch(self.0);
        }
    }
}

#[cfg(not(feature = "dos-profile"))]
mod imp {
    pub struct Scope;

    impl Scope {
        #[inline(always)]
        pub fn new(_part: super::Part) -> Self {
            Scope
        }
    }
}

pub use imp::Scope;

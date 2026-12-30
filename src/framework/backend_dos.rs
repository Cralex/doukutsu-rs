//! MS-DOS backend. The hardware access itself is in `drsdos/src/dos.c`.

use std::any::Any;
use std::ffi::{c_char, CStr};
use std::pin::Pin;

use crate::framework::backend::{
    AudioEvent, Backend, BackendAudio, BackendCallbacks, BackendEventLoop, BackendRenderer, DeviceFormFactor,
};
use crate::framework::context::Context;
use crate::framework::dos_profile::{Part, Scope};
use crate::framework::error::{GameError, GameResult};
use crate::framework::keyboard::ScanCode;
use crate::framework::render::soft_impl::{SoftRenderer, HEIGHT, WIDTH};
use crate::framework::sound::null_impl::NullAudio;
use crate::game::Game;

extern "C" {
    fn drs_video_init() -> i32;
    fn drs_video_describe() -> *const c_char;
    fn drs_video_present(pixels: *const u16);
    fn drs_keyboard_init();
    fn drs_keyboard_read() -> i32;
    fn drs_joystick_read(x: *mut i32, y: *mut i32, buttons: *mut i32) -> i32;
    fn drs_audio_init(rate: i32) -> i32;
    fn drs_audio_describe() -> *const c_char;
    fn drs_audio_wanted(lead: i32) -> i32;
    fn drs_audio_write(frames: *const i16, count: i32);
    fn drs_yield();
}

const SAMPLE_RATE: i32 = 22050;
/// How far ahead of the speaker audio is mixed. Has to cover the longest frame.
const AUDIO_LEAD: i32 = SAMPLE_RATE * 75 / 1000;

fn text(ptr: *const c_char) -> String {
    unsafe { CStr::from_ptr(ptr) }.to_string_lossy().into_owned()
}

pub struct DosBackend;

impl DosBackend {
    pub fn new() -> GameResult<Box<dyn Backend>> {
        Ok(Box::new(DosBackend))
    }
}

impl Backend for DosBackend {
    fn create_event_loop(&self, _ctx: &Context) -> GameResult<Box<dyn BackendEventLoop>> {
        Ok(Box::new(DosEventLoop { extended: false, stick: Joystick::new() }))
    }

    fn as_any(&self) -> &dyn Any {
        self
    }
}

struct DosEventLoop {
    /// An 0xE0 prefix was read and the next scancode belongs to it.
    extended: bool,
    stick: Joystick,
}

impl DosEventLoop {
    fn poll_keyboard(&mut self, game: &mut Game, ctx: &mut Context) {
        loop {
            let code = unsafe { drs_keyboard_read() };
            match code {
                -1 => break,
                0xE0 | 0xE1 => {
                    self.extended = true;
                    continue;
                }
                _ => {}
            }
            let extended = std::mem::take(&mut self.extended);
            if let Some(key) = translate_scancode(code as u8 & 0x7F, extended) {
                send_key(game, ctx, key, code & 0x80 == 0);
            }
        }
    }
}

fn send_key(game: &mut Game, ctx: &mut Context, key: ScanCode, pressed: bool) {
    // The keyboard repeats held keys on its own, which the game must not see as new presses.
    if ctx.keyboard_context.is_key_pressed(key) == pressed {
        return;
    }
    log::info!("Key {:?} {}", key, if pressed { "down" } else { "up" });
    ctx.keyboard_context.set_key(key, pressed);
    let _ = if pressed { game.on_key_down(ctx, key) } else { game.on_key_up(ctx, key) };
}

impl BackendEventLoop for DosEventLoop {
    fn run(&mut self, mut game: Pin<Box<Game>>, mut ctx: Pin<Box<Context>>) {
        ctx.flags.set_form_factor(DeviceFormFactor::Computer);
        ctx.viewport.window_size = (WIDTH as u32, HEIGHT as u32);
        ctx.viewport.recompute();
        if let Err(e) = game.on_resize(&mut ctx) {
            log::error!("Failed to set up the screen: {}", e);
            return;
        }

        unsafe { drs_keyboard_init() };

        while !ctx.shutdown_requested {
            self.poll_keyboard(&mut game, &mut ctx);

            if let Err(e) = game.update(&mut ctx) {
                log::error!("Update failed: {}", e);
                break;
            }

            // Nothing moves between ticks, so there is no point in drawing the same frame again.
            if game.loops == 0 {
                unsafe { drs_yield() };
                continue;
            }

            for (key, pressed) in self.stick.poll() {
                send_key(&mut game, &mut ctx, key, pressed);
            }
            let _scope = Scope::new(Part::Draw);
            if let Err(e) = game.draw(&mut ctx) {
                log::error!("Drawing failed: {}", e);
                break;
            }
        }
    }

    fn new_renderer(&self) -> GameResult<Box<dyn BackendRenderer>> {
        let error = match unsafe { drs_video_init() } {
            0 => {
                log::info!("{}", text(unsafe { drs_video_describe() }));
                return Ok(Box::new(SoftRenderer::new(|pixels| unsafe { drs_video_present(pixels.as_ptr()) })));
            }
            1 | 2 => "This game needs a video card with VESA 2.0 support.",
            3 => "The video card has no 320x240 or 640x480 mode with 65536 colors.",
            _ => "The video mode could not be set.",
        };
        Err(GameError::VideoError(error.to_owned()))
    }

    fn new_audio(&self) -> GameResult<Box<dyn BackendAudio>> {
        let rate = unsafe { drs_audio_init(SAMPLE_RATE) };
        log::info!("{}", text(unsafe { drs_audio_describe() }));
        if rate == 0 {
            return Ok(Box::new(NullAudio));
        }
        Ok(Box::new(DosAudio { rate: rate as u32, paused: false, callback: None, mixed: Vec::new(), output: Vec::new() }))
    }

    fn as_any(&self) -> &dyn Any {
        self
    }
}

/// Mixes from the main loop: nothing here runs inside an interrupt.
struct DosAudio {
    rate: u32,
    paused: bool,
    callback: Option<Box<dyn FnMut(&mut [f32]) + Send>>,
    mixed: Vec<f32>,
    output: Vec<i16>,
}

impl BackendAudio for DosAudio {
    fn sample_rate(&self) -> u32 {
        self.rate
    }

    fn channels(&self) -> u16 {
        2
    }

    fn set_paused(&mut self, paused: bool) {
        self.paused = paused;
    }

    fn update(&mut self) -> Vec<AudioEvent> {
        let Some(callback) = self.callback.as_mut().filter(|_| !self.paused) else { return Vec::new() };
        let frames = unsafe { drs_audio_wanted(AUDIO_LEAD) };
        // Small top-ups cost more in overhead than they are worth.
        if frames >= 128 {
            let _scope = Scope::new(Part::Audio);
            self.mixed.clear();
            self.mixed.resize(frames as usize * 2, 0.0);
            callback(&mut self.mixed);
            self.output.clear();
            self.output.extend(self.mixed.iter().map(|s| unsafe { (s * 32767.0).to_int_unchecked::<i32>() as i16 }));
            unsafe { drs_audio_write(self.output.as_ptr(), frames) };
        }
        Vec::new()
    }

    fn set_callback(&mut self, callback: Box<dyn FnMut(&mut [f32]) + Send>) {
        self.callback = Some(callback);
    }

    fn as_any(&self) -> &dyn Any {
        self
    }
}

/// Turns an analog joystick into key presses for the default controls.
struct Joystick {
    center: Option<(i32, i32)>,
    present: bool,
    held: [bool; 8],
}

impl Joystick {
    const KEYS: [ScanCode; 8] = [
        ScanCode::Left,
        ScanCode::Right,
        ScanCode::Up,
        ScanCode::Down,
        ScanCode::Z,
        ScanCode::X,
        ScanCode::S,
        ScanCode::Q,
    ];

    fn new() -> Self {
        Self { center: None, present: true, held: [false; 8] }
    }

    fn poll(&mut self) -> Vec<(ScanCode, bool)> {
        if !self.present {
            return Vec::new();
        }
        let (mut x, mut y, mut buttons) = (0, 0, 0);
        if unsafe { drs_joystick_read(&mut x, &mut y, &mut buttons) } == 0 {
            self.present = false;
            return Vec::new();
        }
        // Whatever the stick reads first is its resting position.
        let (cx, cy) = *self.center.get_or_insert((x.max(1), y.max(1)));
        let now = [
            x < cx / 2,
            x > cx + cx / 2,
            y < cy / 2,
            y > cy + cy / 2,
            buttons & 1 != 0,
            buttons & 2 != 0,
            buttons & 4 != 0,
            buttons & 8 != 0,
        ];
        let mut changes = Vec::new();
        for i in 0..8 {
            if now[i] != self.held[i] {
                changes.push((Self::KEYS[i], now[i]));
            }
        }
        if !changes.is_empty() {
            log::info!("Joystick at {}, {} (center {}, {}), buttons {:04b}", x, y, cx, cy, buttons);
        }
        self.held = now;
        changes
    }
}

/// Maps set 1 scancodes.
fn translate_scancode(code: u8, extended: bool) -> Option<ScanCode> {
    use ScanCode::*;
    if extended {
        return Some(match code {
            0x1C => NumpadEnter,
            0x1D => RControl,
            0x35 => NumpadDivide,
            0x38 => RAlt,
            0x47 => Home,
            0x48 => Up,
            0x49 => PageUp,
            0x4B => Left,
            0x4D => Right,
            0x4F => End,
            0x50 => Down,
            0x51 => PageDown,
            0x52 => Insert,
            0x53 => Delete,
            _ => return None,
        });
    }
    const MAIN: [ScanCode; 0x59] = [
        Unlabeled, Escape, Key1, Key2, Key3, Key4, Key5, Key6, Key7, Key8, Key9, Key0, Minus, Equals, Backspace, Tab,
        Q, W, E, R, T, Y, U, I, O, P, LBracket, RBracket, Return, LControl, A, S,
        D, F, G, H, J, K, L, Semicolon, Apostrophe, Grave, LShift, Backslash, Z, X, C, V,
        B, N, M, Comma, Period, Slash, RShift, NumpadMultiply, LAlt, Space, Capslock, F1, F2, F3, F4, F5,
        F6, F7, F8, F9, F10, Numlock, Scrolllock, Numpad7, Numpad8, Numpad9, NumpadSubtract, Numpad4, Numpad5, Numpad6,
        NumpadAdd, Numpad1,
        Numpad2, Numpad3, Numpad0, NumpadDecimal, Sysrq, Unlabeled, OEM102, F11, F12,
    ];
    MAIN.get(code as usize).copied().filter(|k| *k != Unlabeled)
}

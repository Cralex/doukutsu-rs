//! Software renderer for machines without a GPU. Draws RGB565 at 320x240.
//!
//! Textures carry run lengths of same-kind (opaque or transparent) pixels, so the common case of an
//! unscaled, untinted sprite turns into a few block copies per row.

use std::any::Any;
use std::cell::RefCell;
use std::rc::Rc;

use crate::common::{Color, Rect};
use crate::framework::backend::{
    BackendRenderer, BackendShader, BackendTexture, BackendVertexBuffer, BufferUsage, VertexData,
};
use crate::framework::dos_profile::{Part, Scope};
use crate::framework::error::{GameError, GameResult};
use crate::framework::graphics::{BlendMode, IndexData};
use crate::framework::render::vertex::VertexDeclaration;

pub const WIDTH: usize = 320;
pub const HEIGHT: usize = 240;

/// Marks transparent pixels. Real magenta is nudged to the neighbouring shade.
const KEY: u16 = 0xF81F;
const OPAQUE_RUN: u8 = 0x80;
const MAX_RUN: u8 = 0x7F;

const fn rgb565(r: u8, g: u8, b: u8) -> u16 {
    let v = ((r as u16 >> 3) << 11) | ((g as u16 >> 2) << 5) | (b as u16 >> 3);
    if v == KEY {
        v ^ 1
    } else {
        v
    }
}

/// Rounds to the nearest integer. On x87 a plain `as` cast has to switch rounding modes and range check.
#[inline(always)]
fn round(v: f32) -> i32 {
    ((v + 12582912.0).to_bits() as i32).wrapping_sub(0x4B40_0000)
}

/// Blends 32 shades of `s` over `d`, all channels at once.
#[inline(always)]
fn lerp565(d: u16, s: u16, a: u32) -> u16 {
    #[inline(always)]
    fn spread(v: u16) -> u32 {
        let v = v as u32;
        (v | v << 16) & 0x07E0_F81F
    }
    let mixed = (spread(d) * (32 - a) + spread(s) * a) >> 5 & 0x07E0_F81F;
    (mixed | mixed >> 16) as u16
}

fn modulate(p: u16, r: u8, g: u8, b: u8) -> u16 {
    #[inline(always)]
    fn scale(v: u16, k: u8) -> u16 {
        (v as u32 * (k as u32 + 1) >> 8) as u16
    }
    scale(p >> 11, r) << 11 | scale(p >> 5 & 63, g) << 5 | scale(p & 31, b)
}

fn combine(d: u16, s: u16, alpha: u32, mode: BlendMode) -> u16 {
    match mode {
        BlendMode::None => s,
        BlendMode::Alpha => lerp565(d, s, alpha),
        BlendMode::Add => {
            let s = lerp565(0, s, alpha);
            ((d >> 11) + (s >> 11)).min(31) << 11
                | ((d >> 5 & 63) + (s >> 5 & 63)).min(63) << 5
                | ((d & 31) + (s & 31)).min(31)
        }
        BlendMode::Multiply => {
            ((d >> 11) * (s >> 11) / 31) << 11 | ((d >> 5 & 63) * (s >> 5 & 63) / 63) << 5 | (d & 31) * (s & 31) / 31
        }
    }
}

/// Like `slice::fill` and `copy_from_slice`, but with the string instructions. The compiler's own loops and library
/// calls take several times as many instructions, which is what counts on old CPUs and in emulators.
#[cfg(target_arch = "x86")]
mod pixels {
    use std::arch::asm;

    #[inline(always)]
    pub fn fill(row: &mut [u16], pixel: u16) {
        if let Some(last) = row.last_mut() {
            *last = pixel;
        }
        unsafe {
            asm!("rep stosd", inout("ecx") row.len() / 2 => _, inout("edi") row.as_mut_ptr() => _,
                in("eax") pixel as u32 * 0x10001, options(nostack, preserves_flags));
        }
    }

    /// Safety: both pointers have to be valid for `count` pixels, without overlap.
    #[inline(always)]
    pub unsafe fn copy(from: *const u16, to: *mut u16, count: usize) {
        if count & 1 != 0 {
            *to.add(count - 1) = *from.add(count - 1);
        }
        // LLVM keeps esi for itself, so it has to be swapped in.
        asm!("xchg esi, {from}", "rep movsd", "mov esi, {from}", from = inout(reg) from => _,
            inout("ecx") count / 2 => _, inout("edi") to => _, options(nostack, preserves_flags));
    }
}

#[cfg(not(target_arch = "x86"))]
mod pixels {
    pub fn fill(row: &mut [u16], pixel: u16) {
        row.fill(pixel);
    }

    pub unsafe fn copy(from: *const u16, to: *mut u16, count: usize) {
        std::ptr::copy_nonoverlapping(from, to, count);
    }
}

struct Surface {
    width: usize,
    height: usize,
    pixels: Vec<u16>,
    /// For each pixel, the length of the run starting there. Empty for render targets.
    runs: Vec<u8>,
}

impl Surface {
    fn new(width: usize, height: usize, fill: u16) -> Self {
        Self { width, height, pixels: vec![fill; width * height], runs: Vec::new() }
    }

    fn build_runs(&mut self) {
        self.runs = vec![0; self.pixels.len()];
        for (pixels, runs) in self.pixels.chunks_exact(self.width).zip(self.runs.chunks_exact_mut(self.width)) {
            let mut previous = 0u8;
            for (pixel, run) in pixels.iter().zip(runs.iter_mut()).rev() {
                let kind = if *pixel == KEY { 0 } else { OPAQUE_RUN };
                let continues = previous != 0 && previous & OPAQUE_RUN == kind && previous & MAX_RUN < MAX_RUN;
                previous = if continues { previous + 1 } else { kind | 1 };
                *run = previous;
            }
        }
    }
}

type SharedSurface = Rc<RefCell<Surface>>;

pub struct SoftTexture(SharedSurface);

impl BackendTexture for SoftTexture {
    fn dimensions(&self) -> (u16, u16) {
        let surface = self.0.borrow();
        (surface.width as u16, surface.height as u16)
    }

    fn as_any(&self) -> &dyn Any {
        self
    }
}

/// Sprites are drawn straight from the vertex list, so vertex buffers hold nothing.
struct SoftVertexBuffer(usize);

impl BackendVertexBuffer for SoftVertexBuffer {
    fn set_data_raw(&mut self, _data: &[u8], _offset: usize) -> GameResult {
        Ok(())
    }

    fn vertex_count(&self) -> usize {
        self.0
    }

    fn as_any(&self) -> &dyn Any {
        self
    }
}

#[derive(Clone, Copy)]
struct Bounds {
    left: i32,
    top: i32,
    right: i32,
    bottom: i32,
}

impl Bounds {
    fn clip(self, other: Bounds) -> Option<Bounds> {
        let b = Bounds {
            left: self.left.max(other.left),
            top: self.top.max(other.top),
            right: self.right.min(other.right),
            bottom: self.bottom.min(other.bottom),
        };
        (b.left < b.right && b.top < b.bottom).then_some(b)
    }
}

pub struct SoftRenderer {
    screen: SharedSurface,
    target: SharedSurface,
    blend: BlendMode,
    clip: Option<Rect>,
    /// A clear of the target that is put off until something is drawn, because scenes like to clear twice.
    pending_clear: Option<u16>,
    present: fn(&[u16]),
}

impl SoftRenderer {
    pub fn new(present: fn(&[u16])) -> Self {
        let screen = Rc::new(RefCell::new(Surface::new(WIDTH, HEIGHT, 0)));
        Self { target: screen.clone(), screen, blend: BlendMode::Alpha, clip: None, pending_clear: None, present }
    }

    fn finish_clear(&mut self) {
        if let Some(pixel) = self.pending_clear.take() {
            let _scope = Scope::new(Part::Clear);
            pixels::fill(&mut self.target.borrow_mut().pixels, pixel);
        }
    }

    /// Draws a texture region given in texels. The first corner is the top left one on screen.
    fn sprite(&self, target: &mut Surface, texture: &Surface, uv: [f32; 4], a: &VertexData, b: &VertexData) {
        let dst = Bounds {
            left: round(a.position.0),
            top: round(a.position.1),
            right: round(b.position.0),
            bottom: round(b.position.1),
        };
        self.blit(target, texture, uv.map(round), dst, a.color);
    }

    fn target_bounds(&self, target: &Surface) -> Bounds {
        let full = Bounds { left: 0, top: 0, right: target.width as i32, bottom: target.height as i32 };
        match self.clip {
            Some(c) => {
                let clip =
                    Bounds { left: c.left as i32, top: c.top as i32, right: c.right as i32, bottom: c.bottom as i32 };
                full.clip(clip).unwrap_or(Bounds { left: 0, top: 0, right: 0, bottom: 0 })
            }
            None => full,
        }
    }

    fn fill(&mut self, area: Bounds, (r, g, b, a): (u8, u8, u8, u8)) {
        let _scope = Scope::new(Part::Fill);
        self.finish_clear();
        let mut target = self.target.borrow_mut();
        let Some(area) = area.clip(self.target_bounds(&target)) else { return };
        let (pixel, alpha, width) = (rgb565(r, g, b), (a as u32 + 4) >> 3, target.width);
        for y in area.top as usize..area.bottom as usize {
            let row = &mut target.pixels[y * width + area.left as usize..y * width + area.right as usize];
            if a == 255 && matches!(self.blend, BlendMode::Alpha | BlendMode::None) {
                pixels::fill(row, pixel);
            } else if a != 0 || self.blend == BlendMode::None {
                for d in row {
                    *d = combine(*d, pixel, alpha, self.blend);
                }
            }
        }
    }

    /// `src` is left, top, right, bottom in texels; left > right or top > bottom mirrors the sprite.
    fn blit(&self, target: &mut Surface, texture: &Surface, src: [i32; 4], dst: Bounds, color: (u8, u8, u8, u8)) {
        let Some(area) = dst.clip(self.target_bounds(target)) else { return };
        let [u0, v0, u1, v1] = src;
        let (dst_w, dst_h) = (dst.right - dst.left, dst.bottom - dst.top);
        let plain = color == (255, 255, 255, 255) && matches!(self.blend, BlendMode::Alpha);

        if plain && u1 - u0 == dst_w && (v1 - v0).abs() == dst_h && !texture.runs.is_empty() {
            let _scope = Scope::new(Part::BlitFast);
            let u = u0 + area.left - dst.left;
            let width = (area.right - area.left).min(texture.width as i32 - u);
            if u < 0 || width <= 0 {
                return;
            }
            let (u, width) = (u as usize, width as usize);
            // Rows outside of the texture are left out.
            let height = texture.height as i32;
            let (first, last, step_v) = if v1 > v0 {
                let skip = v0 - dst.top;
                (area.top.max(-skip), area.bottom.min(height - skip), 1)
            } else {
                let sum = v0 - 1 + dst.top;
                (area.top.max(sum - height + 1), area.bottom.min(sum + 1), -1)
            };
            if first >= last {
                return;
            }
            let v = if step_v > 0 { v0 + first - dst.top } else { v0 - 1 - (first - dst.top) };
            let last_v = v + (last - first - 1) * step_v;
            assert!(v >= 0 && v < height && last_v >= 0 && last_v < height && u + width <= texture.width);
            assert!(first >= 0 && last as usize <= target.height && area.right as usize <= target.width);

            // The checks above keep all of this inside both surfaces.
            unsafe {
                let start = v as usize * texture.width + u;
                let mut from = texture.pixels.as_ptr().add(start);
                let mut runs = texture.runs.as_ptr().add(start);
                let mut to = target.pixels.as_mut_ptr().add(first as usize * target.width + area.left as usize);
                let pitch = texture.width as isize * step_v as isize;
                let mut rows = last - first;
                loop {
                    let run = *runs;
                    if run & OPAQUE_RUN != 0 && (run & MAX_RUN) as usize >= width {
                        pixels::copy(from, to, width);
                    } else {
                        let mut x = 0;
                        while x < width {
                            let run = *runs.add(x);
                            let length = ((run & MAX_RUN) as usize).min(width - x);
                            if run & OPAQUE_RUN != 0 {
                                pixels::copy(from.add(x), to.add(x), length);
                            }
                            x += length;
                        }
                    }
                    rows -= 1;
                    if rows == 0 {
                        break;
                    }
                    from = from.offset(pitch);
                    runs = runs.offset(pitch);
                    to = to.add(target.width);
                }
            }
            return;
        }

        if dst_w <= 0 || dst_h <= 0 {
            return;
        }

        let _scope = Scope::new(Part::BlitSlow);
        // Scaled, mirrored, tinted or blended: walk the texture in 16.16 fixed point.
        let (step_u, step_v) = (((u1 - u0) << 16) / dst_w, ((v1 - v0) << 16) / dst_h);
        let (r, g, b, a) = color;
        let (tinted, alpha) = ((r, g, b) != (255, 255, 255), (a as u32 + 4) >> 3);
        if a == 0 && self.blend != BlendMode::None {
            return;
        }
        let mut fv = (v0 << 16) + step_v / 2 + step_v * (area.top - dst.top);
        for y in area.top..area.bottom {
            let v = fv >> 16;
            fv += step_v;
            if v < 0 || v as usize >= texture.height {
                continue;
            }
            let row = &texture.pixels[v as usize * texture.width..][..texture.width];
            let d = y as usize * target.width;
            let out = &mut target.pixels[d + area.left as usize..d + area.right as usize];
            let mut fu = (u0 << 16) + step_u / 2 + step_u * (area.left - dst.left);
            for d in out {
                let u = (fu >> 16) as usize;
                fu += step_u;
                let Some(&p) = row.get(u) else { continue };
                if p == KEY {
                    if self.blend == BlendMode::None {
                        *d = KEY;
                    }
                    continue;
                }
                let p = if tinted { modulate(p, r, g, b) } else { p };
                *d = if a == 255 && self.blend == BlendMode::Alpha { p } else { combine(*d, p, alpha, self.blend) };
            }
        }
    }
}

impl BackendRenderer for SoftRenderer {
    fn renderer_name(&self) -> String {
        "Software".to_owned()
    }

    fn clear(&mut self, color: Color) {
        let (r, g, b, a) = color.to_rgba();
        self.pending_clear = Some(if a == 0 { KEY } else { rgb565(r, g, b) });
    }

    fn present(&mut self) -> GameResult {
        self.finish_clear();
        let _scope = Scope::new(Part::Present);
        (self.present)(&self.screen.borrow().pixels);
        Ok(())
    }

    fn create_texture_mutable(&mut self, width: u16, height: u16) -> GameResult<Box<dyn BackendTexture>> {
        Ok(Box::new(SoftTexture(Rc::new(RefCell::new(Surface::new(width as usize, height as usize, KEY))))))
    }

    fn create_texture(&mut self, width: u16, height: u16, data: &[u8]) -> GameResult<Box<dyn BackendTexture>> {
        let mut surface = Surface::new(width as usize, height as usize, KEY);
        for (out, p) in surface.pixels.iter_mut().zip(data.chunks_exact(4)) {
            if p[3] >= 128 {
                *out = rgb565(p[0], p[1], p[2]);
            }
        }
        surface.build_runs();
        Ok(Box::new(SoftTexture(Rc::new(RefCell::new(surface)))))
    }

    fn set_blend_mode(&mut self, blend: BlendMode) -> GameResult {
        self.blend = blend;
        Ok(())
    }

    fn set_render_target(&mut self, texture: Option<&Box<dyn BackendTexture>>) -> GameResult {
        self.finish_clear();
        self.target = match texture {
            Some(texture) => downcast(texture)?.0.clone(),
            None => self.screen.clone(),
        };
        Ok(())
    }

    fn draw_rect(&mut self, rect: Rect, color: Color) -> GameResult {
        let area = Bounds {
            left: rect.left as i32,
            top: rect.top as i32,
            right: rect.right as i32,
            bottom: rect.bottom as i32,
        };
        self.fill(area, color.to_rgba());
        Ok(())
    }

    fn draw_outline_rect(&mut self, rect: Rect, line_width: usize, color: Color) -> GameResult {
        let w = line_width as isize;
        self.draw_rect(Rect::new(rect.left, rect.top, rect.right, rect.top + w), color)?;
        self.draw_rect(Rect::new(rect.left, rect.bottom - w, rect.right, rect.bottom), color)?;
        self.draw_rect(Rect::new(rect.left, rect.top + w, rect.left + w, rect.bottom - w), color)?;
        self.draw_rect(Rect::new(rect.right - w, rect.top + w, rect.right, rect.bottom - w), color)
    }

    fn set_clip_rect(&mut self, rect: Option<Rect>) -> GameResult {
        self.clip = rect;
        Ok(())
    }

    /// Every caller in the game draws axis-aligned quads as six vertices: vertex 1 is the top left corner and
    /// vertex 5 the bottom right one.
    fn draw_triangles(
        &mut self,
        vertices: &[VertexData],
        texture: Option<&Box<dyn BackendTexture>>,
        shader: BackendShader,
    ) -> GameResult {
        let surface = match (texture, shader) {
            (Some(texture), BackendShader::Texture) => Some(downcast(texture)?.0.clone()),
            _ => None,
        };

        self.finish_clear();
        for quad in vertices.chunks_exact(6) {
            let (a, b) = (&quad[1], &quad[5]);
            let Some(surface) = &surface else {
                let dst = Bounds {
                    left: round(a.position.0),
                    top: round(a.position.1),
                    right: round(b.position.0),
                    bottom: round(b.position.1),
                };
                self.fill(dst, a.color);
                continue;
            };
            if Rc::ptr_eq(surface, &self.target) {
                continue;
            }
            let texture = surface.borrow();
            let (w, h) = (texture.width as f32, texture.height as f32);
            let uv = [a.uv.0 * w, a.uv.1 * h, b.uv.0 * w, b.uv.1 * h];
            self.sprite(&mut self.target.borrow_mut(), &texture, uv, a, b);
        }
        Ok(())
    }

    fn draw_sprites(&mut self, corners: &[VertexData], texture: &Box<dyn BackendTexture>) -> GameResult {
        self.finish_clear();
        let surface = &downcast(texture)?.0;
        if Rc::ptr_eq(surface, &self.target) {
            return Ok(());
        }
        let (texture, mut target) = (surface.borrow(), self.target.borrow_mut());
        for sprite in corners.chunks_exact(2) {
            let (a, b) = (&sprite[0], &sprite[1]);
            self.sprite(&mut target, &texture, [a.uv.0, a.uv.1, b.uv.0, b.uv.1], a, b);
        }
        Ok(())
    }

    fn draw_triangles_indexed(
        &mut self,
        _vertices: &[VertexData],
        _indices: IndexData,
        _texture: Option<&Box<dyn BackendTexture>>,
        _shader: BackendShader,
    ) -> GameResult {
        // Only debug overlays use indexed geometry.
        Ok(())
    }

    fn create_vertex_buffer(
        &mut self,
        _decl: VertexDeclaration,
        count: usize,
        _usage: BufferUsage,
    ) -> GameResult<Box<dyn BackendVertexBuffer>> {
        Ok(Box::new(SoftVertexBuffer(count)))
    }

    fn as_any(&self) -> &dyn Any {
        self
    }
}

fn downcast(texture: &Box<dyn BackendTexture>) -> GameResult<&SoftTexture> {
    texture
        .as_any()
        .downcast_ref::<SoftTexture>()
        .ok_or_else(|| GameError::RenderError("This texture was not created by the software renderer.".to_owned()))
}

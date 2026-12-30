//! File access for MS-DOS.
//!
//! Game data lives in a single pack file, because many of its names don't fit in 8.3 and opening hundreds of loose
//! files is slow. Saves and settings are ordinary files in the current directory.

use std::collections::BTreeMap;
use std::ffi::{c_char, c_void, CString};
use std::fmt::{self, Debug};
use std::io::{self, Cursor, Read, Seek, SeekFrom, Write};
use std::path::{Path, PathBuf};

use crate::framework::error::{GameError, GameResult};
use crate::framework::vfs::{OpenOptions, VFile, VMetadata, VFS};

extern "C" {
    fn open(path: *const c_char, flags: i32, ...) -> i32;
    fn close(fd: i32) -> i32;
    fn read(fd: i32, buf: *mut c_void, len: usize) -> i32;
    fn write(fd: i32, buf: *const c_void, len: usize) -> i32;
    fn lseek(fd: i32, offset: i32, whence: i32) -> i32;
    fn remove(path: *const c_char) -> i32;
}

// Values from DJGPP's fcntl.h.
const O_RDONLY: i32 = 0x0000;
const O_RDWR: i32 = 0x0002;
const O_WRONLY: i32 = 0x0001;
const O_BINARY: i32 = 0x0004;
const O_CREAT: i32 = 0x0100;
const O_TRUNC: i32 = 0x0800;
const O_APPEND: i32 = 0x1000;

/// An open DOS file handle.
#[derive(Debug)]
pub struct DosFile(i32);

impl DosFile {
    fn open(name: &str, flags: i32) -> io::Result<Self> {
        let name = CString::new(name).map_err(|_| io::ErrorKind::InvalidInput)?;
        let fd = unsafe { open(name.as_ptr(), flags | O_BINARY, 0o666) };
        if fd < 0 {
            Err(io::ErrorKind::NotFound.into())
        } else {
            Ok(Self(fd))
        }
    }
}

impl Drop for DosFile {
    fn drop(&mut self) {
        unsafe { close(self.0) };
    }
}

impl Read for DosFile {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let n = unsafe { read(self.0, buf.as_mut_ptr().cast(), buf.len()) };
        usize::try_from(n).map_err(|_| io::Error::other("read failed"))
    }
}

impl Write for DosFile {
    fn write(&mut self, buf: &[u8]) -> io::Result<usize> {
        let n = unsafe { write(self.0, buf.as_ptr().cast(), buf.len()) };
        match usize::try_from(n) {
            // DOS reports a full disk as a short write.
            Ok(0) if !buf.is_empty() => Err(io::Error::other("disk full")),
            Ok(n) => Ok(n),
            Err(_) => Err(io::Error::other("write failed")),
        }
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

impl Seek for DosFile {
    fn seek(&mut self, pos: SeekFrom) -> io::Result<u64> {
        let (offset, whence) = match pos {
            SeekFrom::Start(n) => (n as i32, 0),
            SeekFrom::Current(n) => (n as i32, 1),
            SeekFrom::End(n) => (n as i32, 2),
        };
        let at = unsafe { lseek(self.0, offset, whence) };
        u64::try_from(at).map_err(|_| io::Error::other("seek failed"))
    }
}

struct Metadata {
    dir: bool,
    len: u64,
}

impl VMetadata for Metadata {
    fn is_dir(&self) -> bool {
        self.dir
    }

    fn is_file(&self) -> bool {
        !self.dir
    }

    fn len(&self) -> u64 {
        self.len
    }
}

fn read_only<T>() -> GameResult<T> {
    Err(GameError::FilesystemError("The data pack is read-only.".to_owned()))
}

/// Read-only file system backed by a pack made with `drsdos/pack.py`.
///
/// Layout, little endian: `DRSPACK1`, entry count (u32), then per entry the offset (u32), size (u32), name length
/// (u16) and name. Names are lowercase and start with a slash.
pub struct PackFS {
    name: String,
    entries: BTreeMap<String, (u32, u32)>,
}

impl PackFS {
    pub fn open(name: &str) -> GameResult<Self> {
        let mut file = DosFile::open(name, O_RDONLY)
            .map_err(|_| GameError::FilesystemError(format!("{name} is missing. It belongs next to the program.")))?;
        let invalid = || GameError::FilesystemError(format!("{name} is damaged."));

        let mut header = [0u8; 16];
        file.read_exact(&mut header)?;
        if &header[..8] != b"DRSPACK1" {
            return Err(invalid());
        }
        let u32_at = |b: &[u8], i: usize| u32::from_le_bytes([b[i], b[i + 1], b[i + 2], b[i + 3]]);
        let (count, table_len) = (u32_at(&header, 8), u32_at(&header, 12) as usize);
        let mut table = vec![0u8; table_len];
        file.read_exact(&mut table)?;

        let mut entries = BTreeMap::new();
        let mut rest = &table[..];
        for _ in 0..count {
            if rest.len() < 10 {
                return Err(invalid());
            }
            let len = u16::from_le_bytes([rest[8], rest[9]]) as usize;
            let path = rest.get(10..10 + len).ok_or_else(invalid)?;
            let path = String::from_utf8(path.to_vec())?;
            entries.insert(path, (u32_at(rest, 0), u32_at(rest, 4)));
            rest = &rest[10 + len..];
        }
        Ok(Self { name: name.to_owned(), entries })
    }

    fn key(path: &Path) -> String {
        let mut key = String::with_capacity(48);
        for part in path.to_string_lossy().split('/').filter(|p| !p.is_empty()) {
            key.push('/');
            key.extend(part.chars().map(|c| c.to_ascii_lowercase()));
        }
        key
    }

    fn is_dir(&self, key: &str) -> bool {
        let prefix = format!("{key}/");
        self.entries.range(prefix.clone()..).next().is_some_and(|(k, _)| k.starts_with(&prefix))
    }
}

impl Debug for PackFS {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "<PackFS {}>", self.name)
    }
}

impl VFS for PackFS {
    fn open_options(&self, path: &Path, options: OpenOptions) -> GameResult<Box<dyn VFile>> {
        if options.write || options.create || options.append || options.truncate {
            return read_only();
        }
        let Some(&(offset, size)) = self.entries.get(&Self::key(path)) else {
            return Err(GameError::ResourceNotFound(path.to_string_lossy().into_owned(), Vec::new()));
        };
        let mut file = DosFile::open(&self.name, O_RDONLY)?;
        file.seek(SeekFrom::Start(offset as u64))?;
        let mut data = vec![0u8; size as usize];
        file.read_exact(&mut data)?;
        Ok(Box::new(MemoryFile(Cursor::new(data))))
    }

    fn mkdir(&self, _path: &Path) -> GameResult {
        read_only()
    }

    fn rm(&self, _path: &Path) -> GameResult {
        read_only()
    }

    fn rmrf(&self, _path: &Path) -> GameResult {
        read_only()
    }

    fn exists(&self, path: &Path) -> bool {
        let key = Self::key(path);
        self.entries.contains_key(&key) || self.is_dir(&key)
    }

    fn metadata(&self, path: &Path) -> GameResult<Box<dyn VMetadata>> {
        let key = Self::key(path);
        if let Some(&(_, size)) = self.entries.get(&key) {
            Ok(Box::new(Metadata { dir: false, len: size as u64 }))
        } else if self.is_dir(&key) {
            Ok(Box::new(Metadata { dir: true, len: 0 }))
        } else {
            Err(GameError::ResourceNotFound(key, Vec::new()))
        }
    }

    fn read_dir(&self, path: &Path) -> GameResult<Box<dyn Iterator<Item = GameResult<PathBuf>>>> {
        let prefix = format!("{}/", Self::key(path));
        let mut names: Vec<&str> = self
            .entries
            .range(prefix.clone()..)
            .take_while(|(k, _)| k.starts_with(&prefix))
            .filter_map(|(k, _)| k[prefix.len()..].split('/').next())
            .collect();
        names.dedup();
        let paths: Vec<_> = names.into_iter().map(|n| Ok(path.join(n))).collect();
        Ok(Box::new(paths.into_iter()))
    }

    fn to_path_buf(&self) -> Option<PathBuf> {
        Some(PathBuf::from(&self.name))
    }
}

#[derive(Debug)]
struct MemoryFile(Cursor<Vec<u8>>);

impl Read for MemoryFile {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        self.0.read(buf)
    }
}

impl Seek for MemoryFile {
    fn seek(&mut self, pos: SeekFrom) -> io::Result<u64> {
        self.0.seek(pos)
    }
}

impl Write for MemoryFile {
    fn write(&mut self, _buf: &[u8]) -> io::Result<usize> {
        Err(io::ErrorKind::PermissionDenied.into())
    }

    fn flush(&mut self) -> io::Result<()> {
        Ok(())
    }
}

/// Saves and settings, stored in the current directory.
#[derive(Debug)]
pub struct DosUserFS;

impl DosUserFS {
    /// Maps a name to 8.3. Long names keep their first four letters and get a hash, so that
    /// `Mod1_Profile1.dat` and `Mod1_Profile2.dat` stay apart.
    fn dos_name(path: &Path) -> String {
        let full = path.to_string_lossy();
        let full = full.trim_start_matches('/');
        let (base, ext) = full.rsplit_once('.').unwrap_or((full, ""));
        let clean = |s: &str, max: usize| -> String {
            s.chars().filter(|c| c.is_ascii_alphanumeric()).take(max).collect::<String>().to_ascii_uppercase()
        };
        let base = if base.len() <= 8 && base.chars().all(|c| c.is_ascii_alphanumeric()) {
            clean(base, 8)
        } else {
            let hash = base.bytes().fold(0x811Cu16, |h, b| (h ^ b as u16).wrapping_mul(0x0193));
            format!("{}{:04X}", clean(base, 4), hash)
        };
        format!("{}.{}", base, clean(ext, 3))
    }

    fn handle(path: &Path, flags: i32) -> io::Result<DosFile> {
        DosFile::open(&Self::dos_name(path), flags)
    }
}

impl VFS for DosUserFS {
    fn open_options(&self, path: &Path, options: OpenOptions) -> GameResult<Box<dyn VFile>> {
        let writes = options.write || options.append;
        let mut flags = match (options.read, writes) {
            (true, true) => O_RDWR,
            (false, true) => O_WRONLY,
            _ => O_RDONLY,
        };
        for (wanted, flag) in [(options.create, O_CREAT), (options.truncate, O_TRUNC), (options.append, O_APPEND)] {
            if wanted {
                flags |= flag;
            }
        }
        Ok(Box::new(Self::handle(path, flags)?))
    }

    fn mkdir(&self, _path: &Path) -> GameResult {
        // Everything is kept in one directory.
        Ok(())
    }

    fn rm(&self, path: &Path) -> GameResult {
        let name = CString::new(Self::dos_name(path)).unwrap_or_default();
        if unsafe { remove(name.as_ptr()) } != 0 {
            return Err(GameError::FilesystemError(format!("Could not remove {}.", path.display())));
        }
        Ok(())
    }

    fn rmrf(&self, path: &Path) -> GameResult {
        self.rm(path)
    }

    fn exists(&self, path: &Path) -> bool {
        Self::handle(path, O_RDONLY).is_ok()
    }

    fn metadata(&self, path: &Path) -> GameResult<Box<dyn VMetadata>> {
        let len = Self::handle(path, O_RDONLY)?.seek(SeekFrom::End(0))?;
        Ok(Box::new(Metadata { dir: false, len }))
    }

    fn read_dir(&self, _path: &Path) -> GameResult<Box<dyn Iterator<Item = GameResult<PathBuf>>>> {
        Ok(Box::new(std::iter::empty()))
    }

    fn to_path_buf(&self) -> Option<PathBuf> {
        None
    }
}

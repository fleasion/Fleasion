//! Basis Universal (ETC1S and UASTC) transcoding through native libktx 4.x,
//! found and loaded on first use. On Windows that is the `ktx.dll` beside
//! libfleasion's own binary, which Fleasion bundles; elsewhere it is the
//! system's libktx, if one is installed

use std::ffi::{OsStr, OsString, c_int, c_uint, c_void};
use std::fmt;
use std::sync::OnceLock;

use super::RgbaImage;

/// `KTX_TEXTURE_CREATE_LOAD_IMAGE_DATA_BIT`
const CREATE_LOAD_IMAGE_DATA: c_uint = 0x01;

/// `KTX_TTF_RGBA32`
const TRANSCODE_RGBA32: c_uint = 13;

/// `KTX_SUCCESS`
const SUCCESS: c_int = 0;

// Field offsets in libktx 4.x's ktxTexture struct on 64-bit builds:
// classId, padding, three pointers, four flag bytes, then the base size.
// The data size and data pointer follow the orientation and key/value data
const BASE_WIDTH_OFFSET: usize = 36;
const BASE_HEIGHT_OFFSET: usize = 40;
const DATA_OFFSET: usize = 112;

type CreateFromMemory = unsafe extern "C" fn(*const u8, usize, c_uint, *mut *mut c_void) -> c_int;
type NeedsTranscoding = unsafe extern "C" fn(*mut c_void) -> c_int;
type TranscodeBasis = unsafe extern "C" fn(*mut c_void, c_uint, c_uint) -> c_int;
type Destroy = unsafe extern "C" fn(*mut c_void);

/// The libktx to transcode with, loaded on first use, or `None` if there is
/// none to load
pub(crate) fn libktx() -> Option<&'static Libktx> {
    static LIBKTX: OnceLock<Option<Libktx>> = OnceLock::new();
    return LIBKTX
        .get_or_init(|| {
            // SAFETY: each candidate is the bundled build or the system's own
            // libktx, both trusted to be libktx 4.x
            return candidates()
                .into_iter()
                .find_map(|candidate| unsafe { Libktx::load(candidate) }.ok());
        })
        .as_ref();
}

/// The paths libktx is loaded from on Windows: the `ktx.dll` in the
/// directory of the binary holding this code. The path is absolute, so the
/// working and executable directories are never searched
#[cfg(windows)]
fn candidates() -> Vec<OsString> {
    return module_directory()
        .map(|directory| directory.join("ktx.dll").into_os_string())
        .into_iter()
        .collect();
}

/// The names libktx is loaded under on macOS, found by the dynamic loader
#[cfg(target_os = "macos")]
fn candidates() -> Vec<OsString> {
    return ["libktx.4.dylib", "libktx.dylib"]
        .map(OsString::from)
        .to_vec();
}

/// The names libktx is loaded under on Linux and other Unixes, found by the
/// dynamic loader in the system's library directories
#[cfg(all(unix, not(target_os = "macos")))]
fn candidates() -> Vec<OsString> {
    return ["libktx.so.4", "libktx.so"].map(OsString::from).to_vec();
}

/// The directory of the DLL or executable this code is linked into, which
/// for Fleasion is libfleasion's compiled module
#[cfg(windows)]
pub(super) fn module_directory() -> Option<std::path::PathBuf> {
    use std::os::windows::ffi::OsStringExt;

    use windows_sys::Win32::System::LibraryLoader::{
        GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS, GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT,
        GetModuleFileNameW, GetModuleHandleExW,
    };

    // The module containing this function's own address
    let mut module = std::ptr::null_mut();
    let flags =
        GET_MODULE_HANDLE_EX_FLAG_FROM_ADDRESS | GET_MODULE_HANDLE_EX_FLAG_UNCHANGED_REFCOUNT;
    let address = module_directory as *const u16;
    // SAFETY: the address is inside this module, which stays loaded
    if unsafe { GetModuleHandleExW(flags, address, &raw mut module) } == 0 {
        return None;
    }

    // Long paths can exceed MAX_PATH, so allow the longest a path can be
    let mut path = vec![0u16; 32_768];
    // SAFETY: the buffer's length is passed with it
    let length = unsafe { GetModuleFileNameW(module, path.as_mut_ptr(), path.len() as u32) };
    let length = length as usize;
    if length == 0 || length >= path.len() {
        return None;
    }
    let path = std::path::PathBuf::from(OsString::from_wide(&path[..length]));
    return path.parent().map(std::path::Path::to_path_buf);
}

/// A loaded libktx, with the four functions transcoding needs
pub(crate) struct Libktx {
    create: CreateFromMemory,
    needs_transcoding: NeedsTranscoding,
    transcode: TranscodeBasis,
    destroy: Destroy,
    // Kept loaded for as long as the functions above are called
    _library: libloading::Library,
}

impl fmt::Debug for Libktx {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str("Libktx")
    }
}

impl Libktx {
    /// Load libktx from a path, or a name the dynamic loader finds
    ///
    /// # Safety
    ///
    /// Loading a library runs its initialization code, and the functions
    /// found are trusted to have libktx 4.x's signatures and struct layout.
    /// `path` must name a genuine 64-bit libktx 4.x build.
    unsafe fn load(path: impl AsRef<OsStr>) -> Result<Self, libloading::Error> {
        // SAFETY: the caller vouches for the library and its signatures
        unsafe {
            let library = libloading::Library::new(path.as_ref())?;
            let create = *library.get::<CreateFromMemory>(b"ktxTexture2_CreateFromMemory\0")?;
            let needs_transcoding =
                *library.get::<NeedsTranscoding>(b"ktxTexture2_NeedsTranscoding\0")?;
            let transcode = *library.get::<TranscodeBasis>(b"ktxTexture2_TranscodeBasis\0")?;
            let destroy = *library.get::<Destroy>(b"ktxTexture2_Destroy\0")?;
            return Ok(Self {
                create,
                needs_transcoding,
                transcode,
                destroy,
                _library: library,
            });
        }
    }

    /// Transcode a Basis-supercompressed KTX2 texture's base level to RGBA,
    /// or `None` when libktx refuses it or it needs no transcoding
    pub fn transcode_rgba(&self, data: &[u8]) -> Option<RgbaImage> {
        let mut texture: *mut c_void = std::ptr::null_mut();
        // SAFETY: data outlives the call, which copies what it keeps
        let error = unsafe {
            (self.create)(
                data.as_ptr(),
                data.len(),
                CREATE_LOAD_IMAGE_DATA,
                &raw mut texture,
            )
        };
        if error != SUCCESS || texture.is_null() {
            return None;
        }

        // Destroy the texture however this returns
        struct Texture<'a>(*mut c_void, &'a Libktx);
        impl Drop for Texture<'_> {
            fn drop(&mut self) {
                // SAFETY: created above and destroyed only here
                unsafe { (self.1.destroy)(self.0) };
            }
        }
        let texture = Texture(texture, self);

        // SAFETY: texture is a live ktxTexture2 from libktx
        unsafe {
            if (self.needs_transcoding)(texture.0) == 0 {
                return None;
            }
            if (self.transcode)(texture.0, TRANSCODE_RGBA32, 0) != SUCCESS {
                return None;
            }

            // The struct is read at libktx 4.x's 64-bit layout, as documented on load
            let base = texture.0.cast::<u8>();
            let width = base.add(BASE_WIDTH_OFFSET).cast::<u32>().read_unaligned();
            let height = base.add(BASE_HEIGHT_OFFSET).cast::<u32>().read_unaligned();
            let pixels = base.add(DATA_OFFSET).cast::<*const u8>().read_unaligned();
            if width == 0 || height == 0 || pixels.is_null() {
                return None;
            }
            let size = super::rgba_size(width, height).ok()?;
            let rgba = std::slice::from_raw_parts(pixels, size).to_vec();
            return RgbaImage::new(width, height, rgba).ok();
        }
    }
}

//! Basis Universal (ETC1S and UASTC) transcoding through native libktx 4.x,
//! loaded at run time from a path the caller trusts, such as the `ktx.dll`
//! Fleasion bundles on Windows

use std::ffi::{OsStr, c_int, c_uint, c_void};
use std::fmt;

#[cfg(feature = "python")]
use pyo3::prelude::*;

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

/// A loaded libktx, with the four functions transcoding needs
#[cfg_attr(feature = "python", pyclass(module = "libfleasion.texture", frozen))]
pub struct Libktx {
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
    /// Load libktx from `path`
    ///
    /// # Safety
    ///
    /// Loading a library runs its initialization code, and the functions
    /// found are trusted to have libktx 4.x's signatures and struct layout.
    /// `path` must name a genuine 64-bit libktx 4.x build.
    pub unsafe fn load(path: impl AsRef<OsStr>) -> Result<Self, libloading::Error> {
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

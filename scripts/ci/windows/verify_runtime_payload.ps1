# Checks the Windows executable's PyInstaller archive for the modules, native
# extensions and DLLs that Fleasion loads lazily at runtime
param(
    [string] $Dist = 'dist'
)

$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true

$exe = Get-ChildItem (Join-Path $Dist 'Fleasion-v*-Windows.exe') | Select-Object -First 1
if (-not $exe) {
    throw "Could not find the Windows executable in $Dist/."
}
$listing = uv run pyi-archive_viewer -r -b -l $exe.FullName | Out-String

$requiredModules = @(
    'fleasion.utils.qt.diagnostics',
    'fleasion.widgets.preview.scene',
    'fleasion.widgets.scene.viewport',
    'fleasion.widgets.scene.gl',
    'libfleasion',
    'libfleasion.animation',
    'libfleasion.asset',
    'libfleasion.compression',
    'libfleasion.csg',
    'libfleasion.keyscan',
    'libfleasion.mesh',
    'libfleasion.rbx',
    'libfleasion.spring',
    'libfleasion.texture',
    'libfleasion.tls',
    'soundfile',
    'sounddevice',
    'cryptography.fernet',
    'h2',
    'h2.connection',
    'h2.config',
    'h2.events',
    'h2.settings',
    'h2.exceptions',
    'hpack',
    'hyperframe',
    'win11toast',
    'win32com.client',
    'win32con'
)
foreach ($requiredModule in $requiredModules) {
    $modulePattern = "(?m)(^|[\s'])$([regex]::Escape($requiredModule))([\s']|$)"
    if ($listing -notmatch $modulePattern) {
        throw "Windows package is missing required runtime module: $requiredModule"
    }
}

$requiredExtensions = @(
    'win32api',
    'win32clipboard',
    'win32crypt',
    'win32file',
    'win32security'
)
foreach ($requiredExtension in $requiredExtensions) {
    $extensionPattern = "(?im)(^|[\\/\s'])$([regex]::Escape($requiredExtension))(?:\.[^\\/\s']+)?\.pyd([\s']|$)"
    if ($listing -notmatch $extensionPattern) {
        throw "Windows package is missing required PyWin32 extension: $requiredExtension"
    }
}

if ($listing -notmatch "(?im)(^|[\\/\s'])libfleasion[\\/]_native(?:\.[^\\/\s']+)?\.pyd([\s']|$)") {
    throw 'Windows package is missing the compiled libfleasion module.'
}
if ($listing -notmatch "(?im)(^|[\\/\s'])libfleasion[\\/]ktx\.dll([\s']|$)") {
    throw 'Windows package is missing libktx beside the compiled libfleasion module.'
}

foreach ($requiredDllPrefix in @('pythoncom', 'pywintypes')) {
    $dllPattern = "(?im)(^|[\\/\s'])$([regex]::Escape($requiredDllPrefix))\d+\.dll([\s']|$)"
    if ($listing -notmatch $dllPattern) {
        throw "Windows package is missing required PyWin32 runtime DLL: $requiredDllPrefix"
    }
}

foreach ($requiredPayload in @('QtOpenGL', 'opengl32sw.dll')) {
    if ($listing -notmatch [regex]::Escape($requiredPayload)) {
        throw "Windows package is missing required graphics payload: $requiredPayload"
    }
}

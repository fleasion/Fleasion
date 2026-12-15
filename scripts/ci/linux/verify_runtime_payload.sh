#!/usr/bin/env bash
# Checks the Linux executable and proxy helper archives for lazily loaded
# runtime modules, and for host libraries that must not be bundled
set -euo pipefail

dist="${1:-dist}"

linux_binary="$(find "$dist" -maxdepth 1 -type f -name 'Fleasion-v*-Linux' -print -quit)"
if [ -z "$linux_binary" ]; then
  echo "Could not find the Linux executable in $dist/." >&2
  exit 1
fi

# The audio backends must come from the host, not the GitHub runner
archive_listing="$(uv run pyi-archive_viewer -b -l "$linux_binary")"
printf '%s\n' "$archive_listing" | grep -Ei 'portaudio|pulse|pipewire|jack|alsa|sound' || true
if [[ "$archive_listing" =~ lib(portaudio|asound|jack|pulse|pulsecommon-|pipewire-) ]]; then
  echo 'Linux package must use host audio backend libraries, not the GitHub runner copies.' >&2
  exit 1
fi

require_modules() {
  local label="$1" listing="$2"
  shift 2
  local module
  for module in "$@"; do
    if ! grep -Eq "(^|[[:space:]'])${module//./\\.}([[:space:]']|$)" <<< "$listing"; then
      echo "$label is missing required runtime module: $module" >&2
      exit 1
    fi
  done
}

required_modules=(
  fleasion.utils.qt.diagnostics
  libfleasion
  libfleasion.animation
  libfleasion.asset
  libfleasion.compression
  libfleasion.csg
  libfleasion.keyscan
  libfleasion.mesh
  libfleasion.rbx
  libfleasion.spring
  libfleasion.texture
  libfleasion.tls
  soundfile
  sounddevice
  cryptography.fernet
  h2
  h2.connection
  h2.config
  h2.events
  h2.settings
  h2.exceptions
  hpack
  hyperframe
  browser_cookie3
)
archive_listing="$(uv run pyi-archive_viewer -r -b -l "$linux_binary")"
require_modules 'Linux package' "$archive_listing" "${required_modules[@]}"

if ! grep -Eq "(^|[/[:space:]'])libfleasion/_native[^/[:space:]']*\.so([[:space:]']|$)" <<< "$archive_listing"; then
  echo 'Linux package is missing the compiled libfleasion module.' >&2
  exit 1
fi
if grep -Eq "(^|[[:space:]'])libfontconfig\.so" <<< "$archive_listing"; then
  echo "Linux package must use the target system's Fontconfig library." >&2
  exit 1
fi
if grep -Eq 'libQt6(Qml|Quick|VirtualKeyboard)|libqtvirtualkeyboardplugin' <<< "$archive_listing"; then
  echo 'Linux package must not bundle unused Qt virtual-keyboard/QML libraries.' >&2
  exit 1
fi

helper_modules=(
  cryptography.x509
  cryptography.x509.oid
)
helper_listing="$(uv run pyi-archive_viewer -r -b -l "$dist/fleasion-linux-proxy-helper")"
require_modules 'Linux proxy helper' "$helper_listing" "${helper_modules[@]}"

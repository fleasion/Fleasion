#!/usr/bin/env bash
# Checks that Fleasion.app bundles a universal SDL3 that Rosemary can load on
# its own, without falling back to the runner's Homebrew libraries
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
dist="${1:-dist}"
work_dir="${RUNNER_TEMP:-$(mktemp -d)}"

app="$(find "$dist" -maxdepth 1 -type d -name 'Fleasion-v*.app' -print -quit)"
if [ -z "$app" ]; then
  echo "Could not find the macOS app bundle in $dist/." >&2
  exit 1
fi

sdl3="$(find "$app/Contents/Frameworks" -path '*/rosemary-libs/libSDL3.dylib' -type f -print -quit)"
if [ ! -f "$sdl3" ]; then
  echo 'The macOS app bundle is missing rosemary-libs/libSDL3.dylib.' >&2
  exit 1
fi
sdl3_dir="${sdl3%/*}"
test -f "$sdl3_dir/default.metallib"
test -f "$sdl3_dir/LICENSE-SDL3.txt"
lipo "$sdl3" -verify_arch arm64 x86_64
codesign --verify --strict --deep "$app"

smoke="$work_dir/fleasion-sdl3-smoke"
xcrun clang -arch arm64 -arch x86_64 -o "$smoke" "$script_dir/sdl3_smoke.c"

# An empty environment rules out the runner's Homebrew libraries
for arch in arm64 x86_64; do
  /usr/bin/arch "-$arch" /usr/bin/env -i DYLD_LIBRARY_PATH="$sdl3_dir" "$smoke"
done

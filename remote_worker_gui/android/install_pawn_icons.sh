#!/usr/bin/env bash
# Run from remote_worker_gui after Tauri generates the Android project.
set -euo pipefail

resource_dir=src-tauri/gen/android/app/src/main/res
test -d "$resource_dir"
staging=$(mktemp -d)
trap 'rm -rf "$staging"' EXIT
npx --no-install tauri icon src-tauri/icons/android-pawn.svg --output "$staging"
source_dir="$staging/android"

for density in mdpi hdpi xhdpi xxhdpi xxxhdpi; do
  for asset in ic_launcher ic_launcher_foreground ic_launcher_round; do
    relative="mipmap-$density/$asset.png"
    test -s "$source_dir/$relative"
    install -D -m 644 "$source_dir/$relative" "$resource_dir/$relative"
    cmp "$source_dir/$relative" "$resource_dir/$relative"
  done
done

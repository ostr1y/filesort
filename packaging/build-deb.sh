#!/bin/sh
set -eu
umask 022

source_dir=$(CDPATH='' cd -- "$(dirname -- "$0")/.." && pwd)
output_dir=${1:-"$source_dir/dist"}
mkdir -p -- "$output_dir"
output_dir=$(CDPATH='' cd -- "$output_dir" && pwd)
stage=$(mktemp -d)
trap 'rm -rf -- "$stage"' EXIT
trap 'exit 1' HUP INT TERM

root=$stage/root
app_id=io.github.ostr1y.filesort
install -m 0644 -D "$source_dir/packaging/control" "$root/DEBIAN/control"
install -m 0755 -D "$source_dir/packaging/launcher" "$root/usr/bin/filesort"
install -m 0644 -D "$source_dir/packaging/$app_id.desktop" "$root/usr/share/applications/$app_id.desktop"
install -m 0644 -D "$source_dir/packaging/$app_id.svg" "$root/usr/share/icons/hicolor/scalable/apps/$app_id.svg"
install -m 0644 -D "$source_dir/LICENSE" "$root/usr/share/doc/filesort/copyright"
install -m 0644 -D "$source_dir/examples/rules.json" "$root/usr/share/doc/filesort/examples/rules.json"

cd "$source_dir"
for file in filesort/*.py filesort/core/*.py filesort/ui/*.py; do
    install -m 0644 -D "$file" "$root/usr/lib/filesort/$file"
done

# Normalize archive timestamps, ownership and compression settings.
export SOURCE_DATE_EPOCH=0
find "$root" -exec touch -h -d "@$SOURCE_DATE_EPOCH" {} +
dpkg-deb --root-owner-group --threads-max=1 -Zxz -z9 --build "$root" "$output_dir"

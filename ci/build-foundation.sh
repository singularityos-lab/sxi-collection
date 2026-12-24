#!/usr/bin/env bash
# Builds an application, or the libraries the applications share, as the
# payload of a bundle. It needs the buildroot host tools and the toolkit tree
# that package/singularity-toolkit of the os repository builds.
#
# usage: build-foundation.sh APP|toolkit OUT
#   TOOLKIT_SCRIPTS  package/singularity-toolkit of the os repository
#   TOOLKIT_TREE     tree made by its build-libraries
#   FOUNDATION_*     compiler, target and sysroot, as for that package
set -euo pipefail

id=$1
out=$2
here=$(cd "$(dirname "$0")" && pwd)
apps=/run/sxi/apps
interface=$(find "$TOOLKIT_TREE/lib" -type f -name '*.so.*' -printf '%f\n' | LC_ALL=C sort | sha256sum)
toolkit=dev.sinty.toolkit.${interface:0:12}
work=$(mktemp -d "${TMPDIR:-/tmp}/app.XXXXXX")
trap 'rm -rf "$work"' EXIT
mkdir -p "$out"

pack() {
  tar -cf "$out/payload.tar" --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -C "$1" .
}

if [ "$id" = toolkit ]; then
  payload=$work/payload
  mkdir -p "$payload/lib"
  find "$TOOLKIT_TREE/lib" -type f -name '*.so.*' -exec install -m 0755 -t "$payload/lib" {} +
  "$STRIP" --strip-unneeded "$payload"/lib/*
  for library in "$payload"/lib/*; do
    patchelf --set-rpath "$apps/$toolkit/lib" "$library"
  done
  jq -n --arg id "$toolkit" --arg version "$(date -u +%Y.%m.%d)" \
    --arg image "lib/$(basename "$(readlink -f "$TOOLKIT_TREE/lib/libsinty.so")")" \
    '{id: $id, version: $version, image: $image}' > "$out/info.json"
  pack "$payload"
  exit
fi

app=$(jq -ce --arg id "$id" '.[] | select(.id == $id and .foundation)' "$here/apps.json")
repo=$(jq -r .repo <<<"$app")
commit=$(jq -r .commit <<<"$app")
prefix=$apps/$id
mkdir "$work/src"
curl -fsSL --retry 5 "https://github.com/singularityos-lab/$repo/archive/$commit.tar.gz" |
  tar -xz --strip-components=1 -C "$work/src"

siblings=$work/siblings
mkdir "$siblings"
while read -r sibling; do
  commit=$(jq -re --arg repo "$sibling" '.[] | select(.repo == $repo) | .commit' "$here/apps.json")
  mkdir "$siblings/$sibling"
  curl -fsSL --retry 5 "https://github.com/singularityos-lab/$sibling/archive/$commit.tar.gz" |
    tar -xz --strip-components=1 -C "$siblings/$sibling"
done < <(find "$work/src" -name foundation.package -exec sed -nE 's|.* path \.\./\.\./(singularity-[^/]+)/.*|\1|p' {} + | sort -u)
export TOOLKIT_SIBLINGS=$siblings

options=()
export LDFLAGS="-Wl,--enable-new-dtags,-rpath,$apps/$toolkit/lib"
while read -r option member; do
  file=$(sed -n 's/^name //p' "$work/src/$member/foundation.package")
  grep -q "^member .* $member library" "$work/src/foundation.workspace" && file=lib$file.so
  mkdir -p "$work/src/build-foundation"
  sh "$TOOLKIT_SCRIPTS/build-program" "$work/src" "$member" "$work/src/build-foundation/$file" </dev/null
  options+=("-D$option=$work/src/build-foundation/$file")
done < <(jq -r '.foundation | to_entries[] | "\(.key) \(.value)"' <<<"$app")
unset LDFLAGS

meson setup "$work/build" "$work/src" --cross-file "$MESON_CROSS_FILE" \
  --prefix "$prefix" --libdir lib --buildtype release -Diride=enabled "${options[@]}"
ninja -C "$work/build"
DESTDIR="$work/stage" meson install -C "$work/build" --no-rebuild --skip-subprojects

payload="$work/stage$prefix"
rm -rf "$payload/include" "$payload/lib/pkgconfig" "$payload/share/vala" "$payload/share/locale"
while IFS= read -r -d '' link; do
  real=$(readlink -f "$link")
  case "$real" in
    "$(readlink -f "$payload")"/*) cp --remove-destination "$real" "$link" ;;
    *) echo "$link points outside the application"; exit 1 ;;
  esac
done < <(find "$payload" -type l -print0)
find "$payload" -mindepth 1 -type d -empty -delete
[ -n "$(ls "$payload/bin")" ] || { echo "$id installs no binary"; exit 1; }
[ -f "$payload/share/icons/hicolor/scalable/apps/$id.iride" ] || { echo "$id installs no Iride icon"; exit 1; }
mkdir -p "$payload/share/sxi"
echo "$toolkit" > "$payload/share/sxi/requires"

version=$(meson introspect --projectinfo "$work/build" | jq -r .version)
[ "$version" != undefined ] || version=0.1.0
jq -n --arg version "$version" '{version: $version}' > "$out/info.json"
pack "$payload"

#!/usr/bin/env bash
set -euo pipefail

id=$1
arch=$2
out=$3
here=$(cd "$(dirname "$0")" && pwd)
app=$(jq -ce --arg id "$id" '.[] | select(.id == $id)' "$here/apps.json")
guest=$(jq -c .guest <<<"$app")
field() { jq -r ".$1" <<<"$guest"; }
work=$(mktemp -d "$RUNNER_TEMP/guest.XXXXXX")

fetch() {
  git init -q "$3"
  git -C "$3" fetch -q --depth 1 "https://github.com/singularityos-lab/$1" "$2" </dev/null
  git -C "$3" checkout -q --detach FETCH_HEAD
}

download() {
  curl -fsSL --retry 6 --retry-all-errors --retry-delay 5 -o "$2" "$1" </dev/null
  echo "$3  $2" | sha256sum -c --quiet
}

fetch "$(jq -r .repo <<<"$app")" "$(jq -r .commit <<<"$app")" "$work/src"
fetch os "$(field os)" "$work/os"

download "$(field base.url)" "$work/base.sxi" "$(field base.sha256)"
fsck.erofs --extract="$work/base" "$work/base.sxi" >/dev/null
chmod -R u+w "$work/base"
rm "$work/base.sxi"
images="$work/base/$(field base.images)"

linux=$(field linux.version)
download "https://cdn.kernel.org/pub/linux/kernel/v${linux%%.*}.x/linux-$linux.tar.xz" "$work/linux.tar.xz" "$(field linux.sha256)"
sh "$work/os/board/vm/build-guest-kernel.sh" "$work/linux.tar.xz" "$work/kernel" x86_64
rm -rf "$work/kernel/linux" "$work/linux.tar.xz"
mkdir "$work/images"
mv "$work/kernel/kernel" "$images/initrd.img" "$images/system.disk" "$work/images/"
rm -rf "$work/base"
prepare=$(field 'prepare // empty')
[ -z "$prepare" ] || sh "$work/src/$prepare" "$work/images"

mkdir "$work/foundation"
download "$(field foundation.url)" "$work/foundation.tar.gz" "$(field foundation.sha256)"
tar -xzf "$work/foundation.tar.gz" --strip-components=1 -C "$work/foundation"
launcher="$work/src/$(field launcher)"
(cd "$launcher" && "$work/foundation/bin/foundation" build . --compiler "$work/foundation/bin/foundationc" </dev/null)
launcher="$launcher/build/foundation/app"
strip "$launcher"

payload="$work/payload"
sh "$work/src/$(field script)" "$work/images" "$payload" "$launcher"
rm -rf "$work/images"
[ -x "$payload/$(field image)" ] || { echo "$id has no $arch entry point"; exit 1; }

mkdir -p "$out"
jq -n --arg version "$(field version)" '{version: $version}' > "$out/info.json"
tar -cSf "$out/payload.tar" --owner=0 --group=0 --numeric-owner -C "$payload" .
rm -rf "$work"

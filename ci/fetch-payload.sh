#!/usr/bin/env bash
# Fetches a payload that build-foundation.sh made and checks its digest.
#
# usage: fetch-payload.sh APP OUT
set -euo pipefail

id=$1
out=$2
payloads=$(cd "$(dirname "$0")" && pwd)/payloads.json
release=$(jq -r .release "$payloads")
sha=$(jq -er --arg id "$id" '.sha256[$id]' "$payloads")
mkdir -p "$out"
gh release download "$release" -R "$GITHUB_REPOSITORY" -p "$id.tar" -D "$out"
echo "$sha  $out/$id.tar" | sha256sum -c --quiet
tar -xf "$out/$id.tar" -C "$out"
rm "$out/$id.tar"

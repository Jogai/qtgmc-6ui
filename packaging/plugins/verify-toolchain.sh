#!/usr/bin/env bash
# Verify every pinned Zig toolchain tarball (the build tools of zsmooth and vszip) against its signed release:
# the sha256 pin in plugins.json AND the minisign signature published next to the tarball on ziglang.org.
# Run it whenever a toolchain pin is bumped, before the new hash is trusted. Needs minisign (extra/minisign).
#   packaging/plugins/verify-toolchain.sh [COMPONENT...]     default: every component with a toolchain
set -euo pipefail

# Zig release key, as printed on https://ziglang.org/download/ (compare it there if this ever fails)
key='RWSGOq2NVecA2UPNdBUZykf1CCb147pkmdtYxgb3Ti+JO/wCYvhbAb/U'
here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

command -v minisign >/dev/null || { echo "verify-toolchain: minisign is missing (pacman -S minisign)" >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

comps=("$@")
if [[ ${#comps[@]} -eq 0 ]]; then
    mapfile -t comps < <(python3 -I "$here/manifest.py" names everything)
fi
declare -A done_files=()
for comp in "${comps[@]}"; do
    file=$(python3 -I "$here/manifest.py" toolchain "$comp" | cut -f1)
    [[ -n $file && -z ${done_files[$file]:-} ]] || continue
    done_files[$file]=1
    read -r _ _ url sha < <(python3 -I "$here/manifest.py" sources "$comp" | awk -F'\t' -v f="$file" '$2 == f')
    [[ -n ${url:-} && -n ${sha:-} ]] || { echo "verify-toolchain: no pin for $file in plugins.json" >&2; exit 1; }
    curl -fsSL "$url" -o "$work/$file"
    curl -fsSL "$url.minisig" -o "$work/$file.minisig"
    got=$(sha256sum "$work/$file" | cut -d' ' -f1)
    [[ $got == "$sha" ]] || { echo "verify-toolchain: $file sha256 $got differs from the pin $sha" >&2; exit 1; }
    minisign -Vm "$work/$file" -x "$work/$file.minisig" -P "$key"
    echo "verify-toolchain: $file ($comp) is the signed official release and matches the pin"
done
[[ ${#done_files[@]} -gt 0 ]] || { echo "verify-toolchain: no toolchain pins found" >&2; exit 1; }

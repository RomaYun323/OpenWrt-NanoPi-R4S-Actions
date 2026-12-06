#!/usr/bin/env bash
set -Eeuo pipefail

[[ $# == 3 ]] || { echo "Usage: $0 INPUT_ZH_CN_PO OUTPUT_ZH_TW_PO APP_NAME" >&2; exit 2; }
input="$1" output="$2" app="$3"
[[ -f "$input" && "$app" =~ ^[a-z0-9][a-z0-9+_.-]*$ ]] || { echo 'Invalid PO input or app name' >&2; exit 2; }
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"
opencc_bin="${OPENCC_BIN:-opencc}"
opencc_config="${OPENCC_CONFIG:-s2tw.json}"
portable_root="$project_root/.cache/opencc-portable/root"
if ! command -v "$opencc_bin" >/dev/null 2>&1 && [[ -x "$portable_root/usr/bin/opencc" ]]; then
    opencc_bin="$portable_root/usr/bin/opencc"
    opencc_config="${OPENCC_CONFIG:-$portable_root/usr/share/opencc/s2tw.json}"
    export LD_LIBRARY_PATH="$portable_root/usr/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
command -v "$opencc_bin" >/dev/null 2>&1 || { echo 'OpenCC is required' >&2; exit 1; }
command -v msgfmt >/dev/null 2>&1 || { echo 'gettext msgfmt is required' >&2; exit 1; }
mkdir -p "$(dirname -- "$output")"
tmp="$(mktemp)"
trap 'rm -f -- "$tmp"' EXIT
"$opencc_bin" -c "$opencc_config" -i "$input" -o "$tmp"
sed -e 's/Language-Team: Chinese (Simplified)/Language-Team: Chinese (Traditional)/' \
    -e 's/Language: zh_CN/Language: zh_TW/' \
    -e 's/Language: zh-CN/Language: zh-TW/' "$tmp" > "$output"
msgfmt --check -o /dev/null "$output"

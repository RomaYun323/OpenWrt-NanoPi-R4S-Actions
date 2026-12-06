#!/usr/bin/env bash
set -Eeuo pipefail

[[ $# == 7 ]] || { echo 'Usage: prepare-third-party-package.sh NAME URL SOURCE DEST REF COMMIT LANGUAGE' >&2; exit 2; }
name="$1" url="$2" source_dir="$3" package_dir="$4" ref="$5" commit="$6" language="$7"
project_root="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.." && pwd)"

case "$name:$url" in
    smartdns:https://github.com/pymumu/smartdns.git|luci-app-smartdns:https://github.com/pymumu/smartdns.git)
        bash "$project_root/scripts/prepare-smartdns-packages.sh" \
            "$name" "$source_dir" "$package_dir" "$commit" "$language"
        ;;
    sing-box:https://github.com/SagerNet/sing-box.git)
        [[ "$ref" =~ ^v([0-9]+\.[0-9]+\.[0-9]+(-(alpha|beta|rc)[.-]?[0-9]+)?)$ ]] || { echo "Unsupported sing-box release: $ref" >&2; exit 2; }
        version="${BASH_REMATCH[1]}"
        sdk_dir="$(cd -- "$(dirname -- "$package_dir")/.." && pwd)"
        recipe_dir="$sdk_dir/feeds/packages/net/sing-box"
        [[ -f "$recipe_dir/Makefile" && -d "$recipe_dir/files" ]] || {
            echo 'The SDK packages feed has no sing-box recipe' >&2; exit 1;
        }
        rm -rf -- "$package_dir"
        mkdir -p "$package_dir" "$sdk_dir/dl"
        cp -a "$recipe_dir/." "$package_dir/"
        archive="sing-box-$version.tar.gz"
        staging="$(mktemp -d)"
        trap 'rm -rf -- "$staging"' EXIT
        mkdir -p "$staging/sing-box-$version"
        cp -a "$source_dir/." "$staging/sing-box-$version/"
        rm -rf -- "$staging/sing-box-$version/.git"
        tar -C "$staging" -czf "$sdk_dir/dl/$archive" "sing-box-$version"
        hash="$(sha256sum "$sdk_dir/dl/$archive" | cut -d ' ' -f 1)"
        python3 - "$package_dir/Makefile" "$version" "$hash" <<'PY'
import re
import sys
from pathlib import Path

path = Path(sys.argv[1])
body = path.read_text()
body = body.replace('include ../../lang/golang/golang-package.mk',
                    'include $(TOPDIR)/feeds/packages/lang/golang/golang-package.mk')
if 'include $(TOPDIR)/feeds/packages/lang/golang/golang-package.mk' not in body:
    raise SystemExit('Unsupported sing-box Go recipe layout')
for key, value in (("PKG_VERSION", sys.argv[2]), ("PKG_HASH", sys.argv[3])):
    body, count = re.subn(rf"^{key}:=.*$", f"{key}:={value}", body, count=1, flags=re.M)
    if count != 1:
        raise SystemExit(f"Missing {key} in sing-box recipe")
default_package = re.search(r"^define Package/sing-box-default\n(.*?)^endef$", body, re.M | re.S)
if default_package is None:
    raise SystemExit('Missing default sing-box package definition')
dependencies = re.search(r"^  DEPENDS:=(.*)$", default_package.group(1), re.M)
if dependencies is None:
    raise SystemExit('Missing sing-box runtime dependencies')
missing = [name for name in ('+firewall4', '+kmod-nft-queue')
           if name not in dependencies.group(1).split()]
if missing:
    start = default_package.start(1) + dependencies.start(1)
    end = default_package.start(1) + dependencies.end(1)
    body = body[:start] + dependencies.group(1) + ' ' + ' '.join(missing) + body[end:]
path.write_text(body)
PY
        ;;
    *)
        cp -a "$source_dir" "$package_dir"
        rm -rf -- "$package_dir/.git"
        if [[ "$language" == 'zh_Hant' && "$name" == luci-app-* \
            && -d "$package_dir/po/zh_Hans" ]]; then
            for po in "$package_dir"/po/zh_Hans/*.po; do
                [[ -f "$po" ]] || continue
                target="$package_dir/po/zh_Hant/$(basename "$po")"
                [[ -f "$target" ]] && continue
                bash "$project_root/scripts/convert-luci-po-zh-tw.sh" \
                    "$po" "$target" "${name#luci-app-}"
            done
        fi
        ;;
esac

#!/usr/bin/env python3
"""Fetch and verify the official SmartDNS OpenWrt APK for ImageBuilder."""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import shutil
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path


def fetch(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "OpenWrt-NanoPi-R4S-Builder"})
    with urllib.request.urlopen(request, timeout=120) as response:
        return response.read()


def release_asset(ref: str) -> tuple[str, str]:
    page = html.unescape(fetch(f"https://github.com/smartdns/smartdns/releases/expanded_assets/{ref}").decode())
    pattern = rf'href="/smartdns/smartdns/releases/download/{re.escape(ref)}/(smartdns\.[^"/]+\.aarch64-openwrt-all\.apk)"'
    matches = list(re.finditer(pattern, page))
    if len(matches) != 1:
        raise RuntimeError(f"Expected one official aarch64 OpenWrt APK for {ref}; found {len(matches)}")
    match = matches[0]
    digest = re.search(r"sha256:([0-9a-f]{64})", page[match.end():match.end() + 1600])
    if digest is None:
        raise RuntimeError("Official release has no SHA-256 for SmartDNS APK")
    return match.group(1), digest.group(1)


def verify_package(apk: Path, apk_bin: Path) -> str:
    subprocess.run([str(apk_bin), "--allow-untrusted", "verify", str(apk)], check=True, capture_output=True)
    with tempfile.TemporaryDirectory(prefix="smartdns-apk-check-") as temporary:
        directory = Path(temporary)
        root = directory / "root"
        (root / "lib/apk/db").mkdir(parents=True)
        (root / "etc/apk").mkdir(parents=True)
        (root / "lib/apk/db/installed").touch()
        (root / "etc/apk/world").touch()
        index = directory / "packages.adb"
        subprocess.run([str(apk_bin), "--allow-untrusted", "mkndx", "--output", str(index), str(apk)], check=True, capture_output=True)
        result = subprocess.run(
            [str(apk_bin), "--allow-untrusted", "--root", str(root), "--arch", "aarch64_generic",
             "--repository", str(index), "query", "--from", "repositories",
             "--fields", "name,version,arch,depends", "--format", "json", "smartdns"],
            check=True, capture_output=True, text=True,
        )
        packages = json.loads(result.stdout)
        if len(packages) != 1:
            raise RuntimeError("Official APK index did not contain exactly one SmartDNS package")
        package = packages[0]
        version = package.get("version")
        if (package.get("name") != "smartdns" or package.get("arch") not in {"aarch64_generic", "aarch64", "all", "noarch"}
                or not isinstance(version, str) or not re.fullmatch(r"[0-9][A-Za-z0-9._+-]*", version)):
            raise RuntimeError(f"Official APK has unexpected metadata: {package}")
        print(f"Official APK: smartdns {version} ({package['arch']})")
        return version


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("ref")
    parser.add_argument("cache_dir", type=Path)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("apk_bin", type=Path)
    args = parser.parse_args()
    if not re.fullmatch(r"Release[0-9][A-Za-z0-9._-]*", args.ref):
        raise RuntimeError("Unsupported SmartDNS release tag")
    filename, expected = release_asset(args.ref)
    args.cache_dir.mkdir(parents=True, exist_ok=True)
    cached = args.cache_dir / filename
    if not cached.is_file() or hashlib.sha256(cached.read_bytes()).hexdigest() != expected:
        partial = cached.with_suffix(".part")
        digest = hashlib.sha256()
        try:
            with urllib.request.urlopen(urllib.request.Request(
                f"https://github.com/smartdns/smartdns/releases/download/{args.ref}/{filename}",
                headers={"User-Agent": "OpenWrt-NanoPi-R4S-Builder"}), timeout=120) as response, partial.open("wb") as output:
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
                    digest.update(chunk)
            if digest.hexdigest() != expected:
                raise RuntimeError(f"SHA-256 mismatch for {filename}")
            partial.replace(cached)
        finally:
            partial.unlink(missing_ok=True)
    version = verify_package(cached, args.apk_bin)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    destination = args.output_dir / f"smartdns-{version}.apk"
    shutil.copy2(cached, destination)
    print(f"Using verified upstream APK: {destination}")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, urllib.error.URLError, subprocess.CalledProcessError, OSError, ValueError) as error:
        raise SystemExit(f"Prebuilt SmartDNS APK unavailable: {error}") from error

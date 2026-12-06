#!/usr/bin/env python3
"""Fetch and verify an upstream sing-box OpenWrt APK for ImageBuilder."""

from __future__ import annotations

import argparse
import hashlib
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
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read()


def release_digest(ref: str, filename: str) -> str:
    html = fetch(f"https://github.com/SagerNet/sing-box/releases/expanded_assets/{ref}").decode()
    match = re.search(
        rf'href="/SagerNet/sing-box/releases/download/{re.escape(ref)}/{re.escape(filename)}"',
        html,
    )
    if match is None:
        raise RuntimeError(f"Official release has no {filename}")
    digest = re.search(r"sha256:([0-9a-f]{64})", html[match.end():match.end() + 1600])
    if digest is None:
        raise RuntimeError(f"Official release has no SHA-256 for {filename}")
    return digest.group(1)


def verify_package(apk: Path, apk_bin: Path, version: str, arch: str) -> str:
    subprocess.run([str(apk_bin), "--allow-untrusted", "verify", str(apk)], check=True, capture_output=True)
    with tempfile.TemporaryDirectory(prefix="sing-box-apk-check-") as temporary:
        directory = Path(temporary)
        root = directory / "root"
        (root / "lib/apk/db").mkdir(parents=True)
        (root / "etc/apk").mkdir(parents=True)
        (root / "lib/apk/db/installed").touch()
        (root / "etc/apk/world").touch()
        index = directory / "packages.adb"
        subprocess.run(
            [str(apk_bin), "--allow-untrusted", "mkndx", "--output", str(index), str(apk)],
            check=True, capture_output=True,
        )
        result = subprocess.run(
            [str(apk_bin), "--allow-untrusted", "--root", str(root), "--arch", arch,
             "--repository", str(index), "query", "--from", "repositories",
             "--fields", "name,version,arch,depends", "--format", "json", "sing-box"],
            check=True, capture_output=True, text=True,
        )
        packages = json.loads(result.stdout)
        if len(packages) != 1:
            raise RuntimeError("Official APK index did not contain exactly one sing-box package")
        package = packages[0]
        package_version = package.get("version")
        if (package.get("name") != "sing-box" or package.get("arch") != arch
                or not isinstance(package_version, str)
                or not re.fullmatch(rf"{re.escape(version)}-r[0-9]+", package_version)):
            raise RuntimeError(f"Official APK has unexpected metadata: {package}")
        print(f"Official APK: sing-box {package_version} ({arch})")
        print(f"Dependencies: {', '.join(package.get('depends', []))}")
        return package_version


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("ref")
    parser.add_argument("cache_dir", type=Path)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("apk_bin", type=Path)
    parser.add_argument("--arch", default="aarch64_generic")
    args = parser.parse_args()
    match = re.fullmatch(r"v([0-9]+\.[0-9]+\.[0-9]+(?:-(?:alpha|beta|rc)[.-]?[0-9]+)?)", args.ref)
    if match is None or not re.fullmatch(r"[a-z0-9_]+", args.arch):
        raise RuntimeError("Unsupported sing-box release or architecture")
    version = match.group(1)
    filename = f"sing-box_{version}_openwrt_{args.arch}.apk"
    expected = release_digest(args.ref, filename)
    args.cache_dir.mkdir(parents=True, exist_ok=True)
    cached = args.cache_dir / filename
    if not cached.is_file() or hashlib.sha256(cached.read_bytes()).hexdigest() != expected:
        request = urllib.request.Request(
            f"https://github.com/SagerNet/sing-box/releases/download/{args.ref}/{filename}",
            headers={"User-Agent": "OpenWrt-NanoPi-R4S-Builder"},
        )
        partial = cached.with_suffix(".part")
        digest = hashlib.sha256()
        try:
            with urllib.request.urlopen(request, timeout=120) as response, partial.open("wb") as output:
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
                    digest.update(chunk)
            if digest.hexdigest() != expected:
                raise RuntimeError(f"SHA-256 mismatch for {filename}")
            partial.replace(cached)
        finally:
            partial.unlink(missing_ok=True)
    package_version = verify_package(cached, args.apk_bin, version, args.arch)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    destination = args.output_dir / f"sing-box-{package_version}.apk"
    shutil.copy2(cached, destination)
    print(f"Using verified upstream APK: {destination}")


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, urllib.error.URLError, subprocess.CalledProcessError, OSError, ValueError) as error:
        raise SystemExit(f"Prebuilt sing-box APK unavailable: {error}") from error

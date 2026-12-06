#!/usr/bin/env python3
"""Apply workflow_dispatch package choices to the job's temporary checkout."""

from __future__ import annotations

import argparse
import importlib.util
from pathlib import Path


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("lock_file", type=Path)
    parser.add_argument("--smartdns-source", choices=("release", "prerelease"), required=True)
    parser.add_argument("--smartdns-package", choices=("build", "prebuilt"), required=True)
    parser.add_argument("--sing-box-source", choices=("release", "prerelease"), required=True)
    parser.add_argument("--sing-box-package", choices=("build", "prebuilt"), required=True)
    args = parser.parse_args()

    spec = importlib.util.spec_from_file_location("third_party_locks", Path(__file__).with_name("update-third-party-locks.py"))
    assert spec is not None and spec.loader is not None
    locks = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(locks)

    choices = {
        "smartdns": (args.smartdns_source, args.smartdns_package),
        "luci-app-smartdns": (args.smartdns_source, "build"),
        "sing-box": (args.sing_box_source, args.sing_box_package),
    }
    lines = args.lock_file.read_text(encoding="utf-8").splitlines()
    seen = set()
    for index, line in enumerate(lines):
        fields = line.split()
        if not fields or fields[0].startswith("#") or fields[0] not in choices:
            continue
        if len(fields) != 6:
            raise RuntimeError(f"Expected six lock fields for {fields[0]}")
        name, url, old_mode, ref, commit, _ = fields
        mode, package_mode = choices[name]
        if (name in {"smartdns", "luci-app-smartdns"} and url != "https://github.com/pymumu/smartdns.git") or (
            name == "sing-box" and url != "https://github.com/SagerNet/sing-box.git"
        ):
            raise RuntimeError(f"Unexpected upstream for {name}: {url}")
        if old_mode != mode:
            ref, commit = locks.latest_release(url, mode == "prerelease")
        lines[index] = f"{name} {url} {mode} {ref} {commit} {package_mode}"
        seen.add(name)
        print(f"Action selection: {name} {mode} {package_mode} ({ref})")
    if seen != choices.keys():
        raise RuntimeError(f"Missing package choices in lock file: {', '.join(sorted(choices.keys() - seen))}")
    args.lock_file.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()

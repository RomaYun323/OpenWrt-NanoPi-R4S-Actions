#!/usr/bin/env python3
"""Update third-party lock files from their declared Git refs."""

from __future__ import annotations

import argparse
import base64
import datetime
import functools
import json
import re
import subprocess
import tempfile
import urllib.error
import urllib.request
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
LOCK_DIR = PROJECT_ROOT / "configs"
SHA_PATTERN = re.compile(r"^[0-9a-f]{40}$")
# Common projects use either v1.2.3-style tags or names such as
# SmartDNS' Release48.4.  Keep the numeric part in group 2 because it is used
# for version ordering below.
TAG_PATTERN = re.compile(r"^((?:v|Release)?)([0-9]+(?:\.[0-9]+){0,3})(.*)$")
GITHUB_URL_PATTERN = re.compile(r"^https://github\.com/([^/]+)/([^/]+?)(?:\.git)?$")


def git_ls_remote(*args: str) -> list[str]:
    try:
        result = subprocess.run(
            ["git", "ls-remote", *args],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as error:
        message = error.stderr.strip() or error.stdout.strip() or str(error)
        raise RuntimeError(f"git ls-remote failed: {message}") from error
    return result.stdout.splitlines()


def github_repository(url: str) -> tuple[str, str] | None:
    match = GITHUB_URL_PATTERN.fullmatch(url)
    if not match:
        return None
    return match.group(1), match.group(2)


def github_api(path: str) -> object:
    request = urllib.request.Request(
        f"https://api.github.com{path}",
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "OpenWrt-NanoPi-R4S-Builder",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"GitHub API request failed ({error.code}): {path} {detail}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"GitHub API request failed: {path} {error.reason}") from error


def github_file(url: str, commit: str, path: str) -> str | None:
    repository = github_repository(url)
    if repository is None:
        return None
    owner, repo = repository
    request = urllib.request.Request(
        f"https://raw.githubusercontent.com/{owner}/{repo}/{commit}/{path}",
        headers={"User-Agent": "OpenWrt-NanoPi-R4S-Builder"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return response.read().decode("utf-8")
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return None
        raise RuntimeError(f"Cannot read {url} {path}: HTTP {error.code}") from error
    except urllib.error.URLError as error:
        raise RuntimeError(f"Cannot read {url} {path}: {error.reason}") from error


@functools.lru_cache(maxsize=32)
def remote_commit_date(url: str, commit: str) -> datetime.datetime:
    with tempfile.TemporaryDirectory(prefix="openwrt-source-version-") as directory:
        subprocess.run(["git", "init", "--quiet", directory], check=True, capture_output=True)
        subprocess.run(
            ["git", "-C", directory, "fetch", "--quiet", "--depth", "1", url, commit],
            check=True, capture_output=True,
        )
        result = subprocess.run(
            ["git", "-C", directory, "show", "-s", "--format=%ct", "FETCH_HEAD"],
            check=True, capture_output=True, text=True,
        )
        return datetime.datetime.fromtimestamp(int(result.stdout.strip()), datetime.timezone.utc)


def literal_make_value(content: str, key: str) -> str | None:
    match = re.search(rf"^{re.escape(key)}\s*[:?]?=\s*([^\s#]+)", content, re.M)
    if not match or "$" in match.group(1):
        return None
    return match.group(1)


def apk_version(name: str, url: str, ref: str, commit: str, package_mode: str = "build") -> str | None:
    if name == "smartdns" and package_mode == "prebuilt":
        return None  # Upstream asset versions are assigned after the source tag is cut.
    if name in {"smartdns", "luci-app-smartdns"} and github_repository(url) == ("pymumu", "smartdns"):
        date = remote_commit_date(url, commit)
        return f"1.{date:%Y.%m.%d}-r1"
    if name == "sing-box" and github_repository(url) == ("SagerNet", "sing-box"):
        match = re.fullmatch(r"v([0-9]+\.[0-9]+\.[0-9]+(?:-(?:alpha|beta|rc)[.-]?[0-9]+)?)", ref)
        return f"{match.group(1)}-r{'0' if package_mode == 'prebuilt' else '1'}" if match else None

    candidates = ("Makefile", f"{name}/Makefile", f"openwrt-{name}/Makefile")
    for path in candidates:
        content = github_file(url, commit, path)
        if content is None or "include $(TOPDIR)/rules.mk" not in content:
            continue
        version = literal_make_value(content, "PKG_VERSION")
        if version is None:
            continue
        release = literal_make_value(content, "PKG_RELEASE")
        if release is None and "luci.mk" in content:
            release = "1"
        return f"{version}-r{release}" if release else version
    return None


def github_ref_commit(url: str, ref_path: str) -> str | None:
    repository = github_repository(url)
    if repository is None:
        return None
    owner, repo = repository
    data = github_api(f"/repos/{owner}/{repo}/git/ref/{ref_path}")
    if not isinstance(data, dict):
        raise RuntimeError(f"Invalid GitHub ref response for {url} {ref_path}")
    target = data.get("object")
    if not isinstance(target, dict):
        raise RuntimeError(f"Missing GitHub ref object for {url} {ref_path}")
    sha = target.get("sha")
    target_type = target.get("type")
    if not isinstance(sha, str) or not SHA_PATTERN.fullmatch(sha):
        raise RuntimeError(f"Invalid GitHub ref sha for {url} {ref_path}")
    if target_type == "tag":
        tag_data = github_api(f"/repos/{owner}/{repo}/git/tags/{sha}")
        if not isinstance(tag_data, dict) or not isinstance(tag_data.get("object"), dict):
            raise RuntimeError(f"Invalid GitHub tag response for {url} {ref_path}")
        peeled_sha = tag_data["object"].get("sha")
        if not isinstance(peeled_sha, str) or not SHA_PATTERN.fullmatch(peeled_sha):
            raise RuntimeError(f"Invalid GitHub peeled tag sha for {url} {ref_path}")
        return peeled_sha
    return sha


def github_tag_commits(url: str) -> dict[str, str] | None:
    repository = github_repository(url)
    if repository is None:
        return None
    owner, repo = repository
    data = github_api(f"/repos/{owner}/{repo}/git/matching-refs/tags")
    if not isinstance(data, list):
        raise RuntimeError(f"Invalid GitHub tag list response for {url}")
    commits: dict[str, str] = {}
    for item in data:
        if not isinstance(item, dict):
            continue
        ref = item.get("ref")
        target = item.get("object")
        if not isinstance(ref, str) or not ref.startswith("refs/tags/"):
            continue
        if not isinstance(target, dict):
            continue
        sha = target.get("sha")
        target_type = target.get("type")
        if not isinstance(sha, str) or not SHA_PATTERN.fullmatch(sha):
            continue
        tag_name = ref.removeprefix("refs/tags/")
        if target_type == "tag":
            commits[tag_name] = github_ref_commit(url, f"tags/{tag_name}") or sha
        else:
            commits[tag_name] = sha
    return commits


def version_key(value: str) -> tuple[int, int, int, int]:
    parts = [int(part) for part in value.split(".")]
    return tuple((parts + [0, 0, 0, 0])[:4])  # type: ignore[return-value]


def release_key(match: re.Match[str]) -> tuple[int, int, int, int, int] | None:
    suffix = match.group(3)
    if re.fullmatch(r"-(?:rc|alpha|beta)[0-9.]*", suffix, re.IGNORECASE):
        return None
    revision_match = re.fullmatch(r"-r([0-9]+)", suffix, re.IGNORECASE)
    revision = int(revision_match.group(1)) if revision_match else 0
    return (*version_key(match.group(2)), revision)


def prerelease_key(match: re.Match[str]) -> tuple[int, int, int, int, int, int] | None:
    suffix = re.fullmatch(r"-(alpha|beta|rc)[.-]?([0-9]+)", match.group(3), re.IGNORECASE)
    if suffix is None:
        return None
    stage = {"alpha": 0, "beta": 1, "rc": 2}[suffix.group(1).lower()]
    return (*version_key(match.group(2)), stage, int(suffix.group(2)))


def remote_branch_commit(url: str, ref: str) -> str:
    branch_ref = f"refs/heads/{ref}"
    try:
        rows = git_ls_remote("--heads", url, branch_ref)
    except RuntimeError:
        commit = github_ref_commit(url, f"heads/{ref}")
        if commit is not None:
            return commit
        raise
    if len(rows) != 1:
        raise RuntimeError(f"Unable to resolve branch {ref} from {url}")
    commit, remote_ref = rows[0].split()
    if remote_ref != branch_ref or not SHA_PATTERN.fullmatch(commit):
        raise RuntimeError(f"Invalid branch response for {url} {ref}")
    return commit


def remote_default_branch(url: str) -> str:
    rows = git_ls_remote("--symref", url, "HEAD")
    for index, row in enumerate(rows):
        if row.startswith("ref: refs/heads/") and row.endswith("\tHEAD"):
            return row.removeprefix("ref: refs/heads/").removesuffix("\tHEAD")
    for candidate in ("main", "master"):
        try:
            remote_branch_commit(url, candidate)
            return candidate
        except RuntimeError:
            continue
    raise RuntimeError(f"Unable to determine default branch from {url}")


def latest_release(url: str, prerelease: bool = False) -> tuple[str, str]:
    tag_commits: dict[str, str] = {}
    peeled_commits: dict[str, str] = {}
    try:
        for row in git_ls_remote("--tags", url):
            fields = row.split()
            if len(fields) != 2 or not SHA_PATTERN.fullmatch(fields[0]):
                continue
            remote_ref = fields[1]
            if not remote_ref.startswith("refs/tags/"):
                continue
            tag_name = remote_ref.removeprefix("refs/tags/")
            if tag_name.endswith("^{}"):
                peeled_commits[tag_name[:-3]] = fields[0]
            else:
                tag_commits[tag_name] = fields[0]
    except RuntimeError:
        github_commits = github_tag_commits(url)
        if github_commits is None:
            raise
        tag_commits = github_commits

    candidates: list[tuple[tuple[int, ...], str, str]] = []
    for tag_name, tag_commit in tag_commits.items():
        match = TAG_PATTERN.fullmatch(tag_name)
        if not match:
            continue
        key = prerelease_key(match) if prerelease else release_key(match)
        if key is None:
            continue
        candidates.append((key, tag_name, peeled_commits.get(tag_name, tag_commit)))
    if not candidates:
        raise RuntimeError(f"No {'pre-release' if prerelease else 'stable release'} tags found for {url}")
    _, ref, commit = max(candidates, key=lambda item: (item[0], item[1]))
    return ref, commit


def add_source(lock_path: Path, name: str, url: str, mode: str, ref: str | None) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9+_.-]*", name):
        raise RuntimeError(f"Invalid package name: {name}")
    if mode not in {"release", "prerelease", "repository"}:
        raise RuntimeError("Source mode must be release, prerelease or repository")
    if mode in {"release", "prerelease"}:
        resolved_ref, commit = latest_release(url, mode == "prerelease")
    else:
        resolved_ref = ref or remote_default_branch(url)
        commit = remote_branch_commit(url, resolved_ref)

    lines = lock_path.read_text(encoding="utf-8").splitlines() if lock_path.exists() else []
    package_mode = "build"
    for raw_line in lines:
        fields = raw_line.strip().split()
        if fields and fields[0] == name and len(fields) == 6:
            package_mode = fields[5]
            break
    entry = f"{name} {url} {mode} {resolved_ref} {commit} {package_mode}"
    replaced = False
    for index, raw_line in enumerate(lines):
        fields = raw_line.strip().split()
        if fields and not raw_line.lstrip().startswith("#") and fields[0] == name:
            lines[index] = entry
            replaced = True
            break
    if not replaced:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(entry)
    lock_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    action = "Updated" if replaced else "Added"
    print(f"{action}: {entry}")


def remove_source(lock_path: Path, name: str) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9+_.-]*", name):
        raise RuntimeError(f"Invalid package name: {name}")
    if not lock_path.exists():
        raise RuntimeError(f"Lock file not found: {lock_path}")
    lines = lock_path.read_text(encoding="utf-8").splitlines()
    kept = []
    removed = False
    for line in lines:
        fields = line.strip().split()
        if fields and not line.lstrip().startswith("#") and fields[0] == name:
            removed = True
            continue
        kept.append(line)
    if removed:
        lock_path.write_text("\n".join(kept) + "\n", encoding="utf-8", newline="\n")
    print(f"{'Removed' if removed else 'Not found'}: {name}")


def sync_sources(lock_path: Path, encoded_sources: str) -> None:
    try:
        # GUI 傳入 URL-safe、去除 padding 的 Base64；同時相容標準 Base64。
        normalized = encoded_sources.replace("-", "+").replace("_", "/")
        normalized += "=" * (-len(normalized) % 4)
        payload = json.loads(base64.b64decode(normalized, validate=True).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise RuntimeError("Invalid encoded third-party source data") from error
    if not isinstance(payload, list):
        raise RuntimeError("Third-party source data must be a list")

    lines = ["# name repository source-mode ref commit package-mode"]
    names: set[str] = set()
    for item in payload:
        if not isinstance(item, dict):
            raise RuntimeError("Invalid third-party source entry")
        name = item.get("Name")
        url = item.get("Url")
        mode = item.get("Mode")
        package_mode = item.get("PackageMode") or "build"
        ref = item.get("Ref") or None
        if not isinstance(name, str) or not isinstance(url, str) or not isinstance(mode, str):
            raise RuntimeError("Invalid third-party source entry fields")
        if package_mode not in {"build", "prebuilt"}:
            raise RuntimeError(f"Invalid package mode for {name}: {package_mode}")
        if package_mode == "prebuilt" and not (
            mode in {"release", "prerelease"} and (
                (name == "sing-box" and url == "https://github.com/SagerNet/sing-box.git") or
                (name == "smartdns" and url == "https://github.com/pymumu/smartdns.git")
            )
        ):
            raise RuntimeError("Official prebuilt APK is supported only for sing-box or smartdns release sources")
        if name in names:
            raise RuntimeError(f"Duplicate package name: {name}")
        names.add(name)
        if mode in {"release", "prerelease"}:
            resolved_ref, commit = latest_release(url, mode == "prerelease")
        elif mode == "repository":
            resolved_ref = ref or remote_default_branch(url)
            commit = remote_branch_commit(url, resolved_ref)
        else:
            raise RuntimeError(f"Invalid source mode: {mode}")
        lines.append(f"{name} {url} {mode} {resolved_ref} {commit} {package_mode}")
        print(f"Resolved: {name} ({mode} {resolved_ref} {commit[:12]})")

    lock_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(f"Wrote {len(payload)} third-party source(s)")


def latest_tag(url: str, current_ref: str, locked_commit: str, prerelease: bool = False) -> tuple[str, str]:
    match = TAG_PATTERN.fullmatch(current_ref)
    if not match:
        raise RuntimeError(f"Unsupported version tag format: {current_ref}")
    prefix = match.group(1)
    current_key = prerelease_key(match) if prerelease else release_key(match)
    if current_key is None:
        raise RuntimeError(f"Tag does not match source mode: {current_ref}")

    try:
        tag_commits: dict[str, str] = {}
        peeled_commits: dict[str, str] = {}
        for row in git_ls_remote("--tags", url):
            fields = row.split()
            if len(fields) != 2 or not SHA_PATTERN.fullmatch(fields[0]):
                continue
            remote_ref = fields[1]
            if not remote_ref.startswith("refs/tags/"):
                continue
            tag_name = remote_ref.removeprefix("refs/tags/")
            if tag_name.endswith("^{}"):
                peeled_commits[tag_name[:-3]] = fields[0]
            else:
                tag_commits[tag_name] = fields[0]
    except RuntimeError:
        github_commits = github_tag_commits(url)
        if github_commits is None:
            raise
        tag_commits = github_commits
        peeled_commits = {}

    remote_current = peeled_commits.get(current_ref, tag_commits.get(current_ref))
    if remote_current is None:
        raise RuntimeError(f"Current tag was removed: {current_ref} ({url})")
    if remote_current != locked_commit:
        raise RuntimeError(f"Current tag was rewritten: {current_ref} ({url})")

    candidates: list[tuple[tuple[int, ...], str, str]] = []
    for tag_name, tag_commit in tag_commits.items():
        candidate = TAG_PATTERN.fullmatch(tag_name)
        if not candidate or candidate.group(1) != prefix:
            continue
        key = prerelease_key(candidate) if prerelease else release_key(candidate)
        if key is None:
            continue
        commit = peeled_commits.get(tag_name, tag_commit)
        candidates.append((key, tag_name, commit))
    if not candidates:
        raise RuntimeError(f"No matching version tags found for {current_ref} ({url})")

    latest_version, latest_ref, latest_commit = max(candidates, key=lambda item: (item[0], item[1]))
    if latest_version <= current_key:
        return current_ref, locked_commit
    return latest_ref, latest_commit


def update_lock(
    path: Path,
    check_only: bool,
    resolved_entries: list[str] | None = None,
    display_rows: list[tuple[str, ...]] | None = None,
    enabled: set[str] | None = None,
) -> int:
    lines = path.read_text(encoding="utf-8").splitlines()
    changes = 0
    for index, raw_line in enumerate(lines):
        stripped = raw_line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        fields = stripped.split()
        if len(fields) not in {4, 5, 6}:
            raise RuntimeError(f"Invalid lock entry: {path}:{index + 1}")
        if len(fields) == 4:
            name, url, ref, commit = fields
            mode = "release" if TAG_PATTERN.fullmatch(ref) else "repository"
            package_mode = "build"
        elif len(fields) == 5:
            name, url, mode, ref, commit = fields
            package_mode = "build"
        else:
            name, url, mode, ref, commit, package_mode = fields
        if mode not in {"release", "prerelease", "repository"}:
            raise RuntimeError(f"Invalid source mode: {path}:{index + 1}")
        if package_mode not in {"build", "prebuilt"}:
            raise RuntimeError(f"Invalid package mode: {path}:{index + 1}")
        if package_mode == "prebuilt" and not (
            mode in {"release", "prerelease"} and (
                (name == "sing-box" and url == "https://github.com/SagerNet/sing-box.git") or
                (name == "smartdns" and url == "https://github.com/pymumu/smartdns.git")
            )
        ):
            raise RuntimeError(f"Unsupported prebuilt source: {path}:{index + 1}")
        if not SHA_PATTERN.fullmatch(commit):
            raise RuntimeError(f"Invalid commit: {path}:{index + 1}")

        if mode == "repository":
            new_ref, new_commit = ref, remote_branch_commit(url, ref)
        else:
            new_ref, new_commit = latest_tag(url, ref, commit, mode == "prerelease")

        version_changed = (new_ref, new_commit) != (ref, commit)
        changed = version_changed or len(fields) != 6
        if changed:
            lines[index] = f"{name} {url} {mode} {new_ref} {new_commit} {package_mode}"
            changes += 1
        if display_rows is not None and (enabled is None or name in enabled):
            try:
                version = apk_version(name, url, new_ref, new_commit, package_mode)
            except (RuntimeError, subprocess.CalledProcessError, ValueError):
                # Display metadata must not prevent source resolution or builds.
                version = None
            display_rows.append((
                name, "update" if version_changed else "current", mode, package_mode, new_ref,
                new_commit[:12], version or "—",
            ))
        if resolved_entries is not None:
            resolved_entries.append(f"{name} {url} {mode} {new_ref} {new_commit} {package_mode}")

    if changes and not check_only:
        path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    return changes


def print_source_table(rows: list[tuple[str, ...]]) -> None:
    headers = ("Package", "Status", "Source", "Package", "Ref", "Commit", "APK version")
    widths = [max(len(row[index]) for row in [headers, *rows]) for index in range(len(headers))]

    def format_row(row: tuple[str, ...]) -> str:
        return "  ".join(value.ljust(width) for value, width in zip(row, widths))

    print(format_row(headers))
    print("  ".join("-" * width for width in widths))
    for row in rows:
        print(format_row(row))


def lock_files() -> list[Path]:
    files = sorted(LOCK_DIR.glob("*.lock"))
    if not files:
        raise RuntimeError(f"No third-party lock files found in {LOCK_DIR}")
    return files


def enabled_packages(path: Path) -> set[str]:
    enabled: set[str] = set()
    for index, raw_line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        package = raw_line.split("#", 1)[0].strip()
        if not package:
            continue
        if not re.fullmatch(r"[a-z0-9][a-z0-9+_.-]*", package):
            raise RuntimeError(f"Invalid package name: {path}:{index}")
        enabled.add(package)
    return enabled


def filter_resolved_entries(entries: list[str], packages_file: Path) -> list[str]:
    enabled = enabled_packages(packages_file)
    filtered: list[str] = []
    seen: set[str] = set()
    for entry in entries:
        name = entry.split(maxsplit=1)[0]
        if name in enabled:
            if name in seen:
                raise RuntimeError(f"Package appears in multiple lock entries: {name}")
            seen.add(name)
            filtered.append(entry)
    missing = sorted(enabled - seen)
    if missing:
        raise RuntimeError(
            f"Enabled third-party packages have no matching lock entry: {', '.join(missing)}"
        )
    return filtered


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="report updates without writing locks")
    parser.add_argument(
        "--resolve-output",
        type=Path,
        help="write latest resolved entries without modifying the lock files",
    )
    parser.add_argument(
        "--packages-file",
        type=Path,
        help="when resolving, include only packages enabled in this file",
    )
    parser.add_argument("--add-source", action="store_true", help="add or update one lock entry")
    parser.add_argument("--remove-source", action="store_true", help="remove one lock entry")
    parser.add_argument("--sync-sources-base64", help="replace and resolve all sources from encoded JSON")
    parser.add_argument("--name", help="OpenWrt package name for --add-source")
    parser.add_argument("--url", help="Git repository URL for --add-source")
    parser.add_argument("--mode", choices=("release", "prerelease", "repository"), help="source mode for --add-source")
    parser.add_argument("--ref", help="branch for repository mode")
    args = parser.parse_args()

    if args.sync_sources_base64:
        sync_sources(LOCK_DIR / "third-party-sources.lock", args.sync_sources_base64)
        return 0

    if args.remove_source:
        if not args.name:
            parser.error("--remove-source requires --name")
        remove_source(LOCK_DIR / "third-party-sources.lock", args.name)
        return 0

    if args.add_source:
        if not args.name or not args.url or not args.mode:
            parser.error("--add-source requires --name, --url and --mode")
        add_source(LOCK_DIR / "third-party-sources.lock", args.name, args.url, args.mode, args.ref)
        return 0

    total = 0
    resolved_entries: list[str] | None = [] if args.resolve_output else None
    display_rows: list[tuple[str, ...]] = []
    enabled = enabled_packages(args.packages_file) if args.packages_file else None
    print("Checking third-party sources...", flush=True)
    for path in lock_files():
        total += update_lock(
            path, args.check or bool(args.resolve_output), resolved_entries,
            display_rows, enabled,
        )
    if args.resolve_output:
        assert resolved_entries is not None
        if args.packages_file:
            resolved_entries = filter_resolved_entries(resolved_entries, args.packages_file)
        args.resolve_output.parent.mkdir(parents=True, exist_ok=True)
        args.resolve_output.write_text(
            "\n".join(resolved_entries) + "\n", encoding="utf-8", newline="\n"
        )
    print_source_table(display_rows)
    print(f"Updates found: {total}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

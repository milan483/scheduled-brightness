#!/usr/bin/env python3
"""Download and verify one exact GitHub release before running its installer."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import hmac
import io
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import zlib
try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 can still show the version error cleanly.
    tomllib = None
from typing import Callable, TextIO
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

REPOSITORY = "milan483/scheduled-brightness"
API_ROOT = f"https://api.github.com/repos/{REPOSITORY}"
MAX_METADATA_BYTES = 1024 * 1024
MAX_CHECKSUM_BYTES = 256
MAX_ARCHIVE_BYTES = 16 * 1024 * 1024
MAX_UNPACKED_BYTES = 16 * 1024 * 1024
MAX_MEMBER_BYTES = 4 * 1024 * 1024
MAX_MEMBERS = 256
MAX_TAR_BYTES = MAX_UNPACKED_BYTES + MAX_MEMBERS * 1024 + 1024 * 1024
HTTP_TIMEOUT_SECONDS = 20
VERSION_PATTERN = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?\Z")
API_HOSTS = frozenset({"api.github.com"})
RELEASE_HOSTS = frozenset({"github.com"})
ASSET_HOSTS = frozenset(
    {
        "github.com",
        "release-assets.githubusercontent.com",
        "objects.githubusercontent.com",
    }
)
Opener = Callable[..., object]


class BootstrapError(RuntimeError):
    """The requested release cannot be downloaded or safely installed."""


class GitHubRateLimitError(BootstrapError):
    """GitHub's API rate limit blocked release metadata retrieval."""


def _read_https_response(
    url: str,
    *,
    opener: Opener,
    maximum: int,
    allowed_hosts: frozenset[str],
) -> tuple[bytes, str]:
    parsed = urlparse(url)
    if parsed.scheme != "https" or parsed.hostname not in allowed_hosts:
        raise BootstrapError("refusing a non-HTTPS or unexpected download host")

    request = Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": "scheduled-brightness-release-installer",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    try:
        response = opener(request, timeout=HTTP_TIMEOUT_SECONDS)
    except HTTPError as exc:
        try:
            body = exc.read(MAX_METADATA_BYTES + 1) if parsed.hostname in API_HOSTS else b""
            headers = exc.headers or {}
            remaining = headers.get("X-RateLimit-Remaining")
            retry_after = headers.get("Retry-After")
            message = body.decode("utf-8", "replace").lower()
            rate_limited = exc.code == 429 or (
                exc.code == 403
                and (
                    remaining == "0"
                    or retry_after is not None
                    or "rate limit" in message
                )
            )
            if parsed.hostname in API_HOSTS and rate_limited:
                raise GitHubRateLimitError("GitHub API rate limit reached") from exc
        finally:
            exc.close()
        raise

    with response:
        final_url_text = response.geturl()
        final_url = urlparse(final_url_text)
        if final_url.scheme != "https" or final_url.hostname not in allowed_hosts:
            raise BootstrapError("GitHub redirected to an unexpected host")
        headers = getattr(response, "headers", {})
        content_length = headers.get("Content-Length")
        if content_length is not None:
            try:
                declared_size = int(content_length)
            except (TypeError, ValueError) as exc:
                raise BootstrapError("download returned an invalid Content-Length") from exc
            if declared_size < 0 or declared_size > maximum:
                raise BootstrapError("download exceeds the configured size limit")
        data = response.read(maximum + 1)
    if len(data) > maximum:
        raise BootstrapError("download exceeds the configured size limit")
    return data, final_url_text


def _release_asset(version: str, *, opener: Opener) -> tuple[str, str, int]:
    if not isinstance(version, str) or VERSION_PATTERN.fullmatch(version) is None:
        raise BootstrapError("version must be an exact numeric release such as 0.2.0")

    tag = f"v{version}"
    metadata_url = f"{API_ROOT}/releases/tags/{tag}"
    raw, _ = _read_https_response(
        metadata_url,
        opener=opener,
        maximum=MAX_METADATA_BYTES,
        allowed_hosts=API_HOSTS,
    )
    try:
        release = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise BootstrapError("GitHub returned invalid release metadata") from exc

    if type(release) is not dict or release.get("tag_name") != tag:
        raise BootstrapError(f"GitHub did not return the requested release {tag}")
    if release.get("draft") is not False or release.get("prerelease") is not False:
        raise BootstrapError("only published, non-prerelease releases can be installed")

    asset_name = f"scheduled-brightness-{version}.tar.gz"
    release_assets = release.get("assets")
    if type(release_assets) is not list:
        raise BootstrapError("GitHub release metadata has no valid asset list")
    assets = [
        item
        for item in release_assets
        if type(item) is dict and item.get("name") == asset_name
    ]
    if len(assets) != 1:
        raise BootstrapError(f"release {tag} must contain exactly one {asset_name} asset")

    asset = assets[0]
    expected_url = (
        f"https://github.com/{REPOSITORY}/releases/download/{tag}/{asset_name}"
    )
    if asset.get("browser_download_url") != expected_url:
        raise BootstrapError("release asset URL does not match the requested repository and tag")

    digest = asset.get("digest")
    if not isinstance(digest, str) or re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is None:
        raise BootstrapError("GitHub release does not provide a valid SHA-256 asset digest")
    size = asset.get("size")
    if type(size) is not int or size <= 0 or size > MAX_ARCHIVE_BYTES:
        raise BootstrapError("release archive has an invalid or excessive size")
    return expected_url, digest.removeprefix("sha256:"), size


def _download_verified_archive(
    url: str,
    digest: str,
    size: int,
    *,
    opener: Opener,
) -> bytes:
    data, _ = _read_https_response(
        url,
        opener=opener,
        maximum=MAX_ARCHIVE_BYTES,
        allowed_hosts=ASSET_HOSTS,
    )
    if len(data) != size:
        raise BootstrapError("downloaded archive size does not match release metadata")
    actual = hashlib.sha256(data).hexdigest()
    if not hmac.compare_digest(actual, digest):
        raise BootstrapError("downloaded archive SHA-256 does not match GitHub release metadata")
    return data


def _download_latest_stable_archive(version: str, *, opener: Opener) -> bytes:
    """Use GitHub's latest-stable redirect and release checksum sidecar.

    GitHub defines the latest release as a published full release, excluding
    drafts and prereleases. This fallback is deliberately limited to that
    release; it cannot establish the prerelease status of an older tag.
    """
    if not isinstance(version, str) or VERSION_PATTERN.fullmatch(version) is None:
        raise BootstrapError("version must be an exact numeric release such as 0.2.0")

    tag = f"v{version}"
    latest_url = f"https://github.com/{REPOSITORY}/releases/latest"
    _, final_url_text = _read_https_response(
        latest_url,
        opener=opener,
        maximum=MAX_METADATA_BYTES,
        allowed_hosts=RELEASE_HOSTS,
    )
    final_url = urlparse(final_url_text)
    expected_path = f"/{REPOSITORY}/releases/tag/{tag}"
    if (
        final_url.path != expected_path
        or final_url.params
        or final_url.query
        or final_url.fragment
    ):
        raise BootstrapError(
            "the requested release is not confirmed as GitHub's latest stable release; "
            "refusing checksum-sidecar fallback because its release eligibility cannot "
            "be verified without API metadata. For an older version, confirm that its "
            "release is published and not marked Pre-release, then verify its archive "
            "manually with the release's .sha256 sidecar"
        )

    archive_name = f"scheduled-brightness-{version}.tar.gz"
    checksum_url = (
        f"https://github.com/{REPOSITORY}/releases/download/{tag}/{archive_name}.sha256"
    )
    checksum_data, _ = _read_https_response(
        checksum_url,
        opener=opener,
        maximum=MAX_CHECKSUM_BYTES,
        allowed_hosts=ASSET_HOSTS,
    )
    try:
        checksum_text = checksum_data.decode("ascii")
    except UnicodeDecodeError as exc:
        raise BootstrapError("release checksum sidecar is not valid ASCII") from exc
    match = re.fullmatch(
        rf"([0-9a-f]{{64}})  {re.escape(archive_name)}\n",
        checksum_text,
    )
    if match is None:
        raise BootstrapError("release checksum sidecar has an invalid format or filename")

    archive_url = (
        f"https://github.com/{REPOSITORY}/releases/download/{tag}/{archive_name}"
    )
    archive, _ = _read_https_response(
        archive_url,
        opener=opener,
        maximum=MAX_ARCHIVE_BYTES,
        allowed_hosts=ASSET_HOSTS,
    )
    if not archive:
        raise BootstrapError("release archive is empty")
    actual = hashlib.sha256(archive).hexdigest()
    if not hmac.compare_digest(actual, match.group(1)):
        raise BootstrapError("downloaded archive SHA-256 does not match its release sidecar")
    return archive


def _safe_extract_archive(data: bytes, version: str, destination: Path) -> Path:
    if tomllib is None:
        raise BootstrapError("Python 3.11 or newer is required")
    expected_root = f"scheduled-brightness-{version}"
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(data), mode="rb") as compressed:
            tar_data = compressed.read(MAX_TAR_BYTES + 1)
    except (OSError, EOFError, zlib.error) as exc:
        raise BootstrapError("release asset is not a valid gzip tar archive") from exc
    if len(tar_data) > MAX_TAR_BYTES:
        raise BootstrapError("release archive expands beyond the configured size limit")
    try:
        archive = tarfile.open(fileobj=io.BytesIO(tar_data), mode="r:")
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise BootstrapError("release asset is not a valid gzip tar archive") from exc

    with archive:
        members: list[tarfile.TarInfo] = []
        try:
            for member in archive:
                members.append(member)
                if len(members) > MAX_MEMBERS:
                    raise BootstrapError("release archive has too many entries")
        except (tarfile.TarError, OSError, EOFError) as exc:
            raise BootstrapError("release asset is not a valid gzip tar archive") from exc
        if not members:
            raise BootstrapError("release archive is empty")

        entries: list[tuple[tarfile.TarInfo, tuple[str, ...]]] = []
        seen: set[str] = set()
        regular_files: set[str] = set()
        total_size = 0
        for member in members:
            raw_name = member.name
            if not isinstance(raw_name, str) or "\\" in raw_name or raw_name.startswith("/"):
                raise BootstrapError("release archive contains an unsafe path")
            normalized = raw_name[:-1] if raw_name.endswith("/") else raw_name
            parts = tuple(normalized.split("/"))
            if (
                not normalized
                or any(part in {"", ".", ".."} for part in parts)
                or parts[0] != expected_root
            ):
                raise BootstrapError("release archive contains a path outside its versioned root")
            key = "/".join(parts)
            if key in seen:
                raise BootstrapError("release archive contains duplicate paths")
            seen.add(key)

            if member.isdir():
                if member.size != 0:
                    raise BootstrapError("release archive contains a non-empty directory entry")
            elif member.isfile():
                if member.size < 0 or member.size > MAX_MEMBER_BYTES:
                    raise BootstrapError("release archive contains an oversized file")
                total_size += member.size
                if total_size > MAX_UNPACKED_BYTES:
                    raise BootstrapError("release archive expands beyond the configured size limit")
                regular_files.add(key)
                if member.sparse is not None:
                    raise BootstrapError("sparse files are not accepted in the release archive")
            else:
                raise BootstrapError("release archive contains a link or special file")
            if member.mode & (stat.S_ISUID | stat.S_ISGID):
                raise BootstrapError("release archive contains an unsafe file mode")
            entries.append((member, parts))

        for _member, parts in entries:
            if any(
                "/".join(parts[:index]) in regular_files
                for index in range(1, len(parts))
            ):
                raise BootstrapError("release archive contains a file used as a parent directory")

        required = {
            f"{expected_root}/install.sh",
            f"{expected_root}/pyproject.toml",
            f"{expected_root}/scheduled_brightness/__init__.py",
        }
        if not required.issubset(regular_files):
            raise BootstrapError("release archive is missing required installer files")

        destination.mkdir(mode=0o700, parents=True, exist_ok=True)
        for member, parts in entries:
            target = destination.joinpath(*parts)
            if member.isdir():
                target.mkdir(mode=0o755, parents=True, exist_ok=True)
                continue
            target.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
            try:
                source = archive.extractfile(member)
                if source is None:
                    raise BootstrapError("release archive contains an unreadable file")
                with source:
                    content = source.read(member.size + 1)
            except (tarfile.TarError, OSError, EOFError) as exc:
                raise BootstrapError("release archive contains an unreadable file") from exc
            if len(content) != member.size:
                raise BootstrapError("release archive file size does not match its header")
            with target.open("xb") as output:
                output.write(content)
            os.chmod(target, 0o755 if member.mode & 0o111 else 0o644)

    source_root = destination / expected_root
    try:
        metadata = tomllib.loads((source_root / "pyproject.toml").read_text(encoding="utf-8"))
        project = metadata["project"]
    except (OSError, UnicodeError, ValueError, KeyError, TypeError) as exc:
        raise BootstrapError("release archive contains invalid project metadata") from exc
    if (
        type(project) is not dict
        or project.get("name") != "scheduled-brightness"
        or project.get("version") != version
    ):
        raise BootstrapError("archive project identity or version does not match the requested release")
    installer = source_root / "install.sh"
    if installer.is_symlink() or not installer.is_file():
        raise BootstrapError("release installer is not a regular file")
    return source_root


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Download and verify one exact Scheduled Brightness GitHub release."
    )
    parser.add_argument(
        "--version",
        required=True,
        help="exact published release version, without the leading v (for example 0.2.0)",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="skip the install confirmation after reviewing the install preview",
    )
    parser.add_argument(
        "--no-guided-setup",
        action="store_true",
        help="pass --no-guided-setup through to the selected release installer",
    )
    return parser


def main(
    argv: list[str] | None = None,
    *,
    opener: Opener = urlopen,
    runner: Callable[..., object] = subprocess.run,
    output: TextIO | None = None,
    error: TextIO | None = None,
) -> int:
    args = _build_parser().parse_args(sys.argv[1:] if argv is None else argv)
    stream = sys.stdout if output is None else output
    errors = sys.stderr if error is None else error

    if os.geteuid() == 0:
        print("Do not run this bootstrap as root; use your desktop user.", file=errors)
        return 2
    if sys.version_info < (3, 11):
        print("Python 3.11 or newer is required.", file=errors)
        return 2

    installer_args: list[str] = []
    if args.yes:
        installer_args.append("--yes")

    try:
        tag = f"v{args.version}"
        print(f"Resolving the exact Scheduled Brightness release {tag}...", file=stream)
        try:
            url, digest, size = _release_asset(args.version, opener=opener)
            archive = _download_verified_archive(url, digest, size, opener=opener)
            print("Release archive SHA-256 verified.", file=stream)
        except GitHubRateLimitError:
            print(
                "GitHub API rate limit reached; checking the latest-stable release "
                "and its SHA-256 sidecar.",
                file=stream,
            )
            archive = _download_latest_stable_archive(args.version, opener=opener)
            print(
                "Latest stable release confirmed; archive SHA-256 verified against "
                "its release sidecar.",
                file=stream,
            )

        with tempfile.TemporaryDirectory(prefix="scheduled-brightness-") as temporary:
            source_root = _safe_extract_archive(archive, args.version, Path(temporary))
            if args.no_guided_setup:
                installer_args.append("--no-guided-setup")
            print(
                "Launching the verified release installer. It will preview managed "
                "files before installation.",
                file=stream,
            )
            result = runner(
                ["/bin/bash", str(source_root / "install.sh"), *installer_args],
                cwd=str(source_root),
                check=False,
            )
            return int(result.returncode)
    except (BootstrapError, HTTPError, URLError, OSError, ValueError) as exc:
        print(f"ERROR: online installation failed: {exc}", file=errors)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

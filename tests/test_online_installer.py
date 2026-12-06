from __future__ import annotations

import gzip
import hashlib
import io
import json
from pathlib import Path
import subprocess
import tarfile
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import install_online


VERSION = "9.8.7"
ROOT = f"scheduled-brightness-{VERSION}"


class FakeResponse:
    def __init__(self, data: bytes, url: str, headers=None):
        self.data = data
        self.url = url
        self.headers = {} if headers is None else headers

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None

    def geturl(self):
        return self.url

    def read(self, _size=-1):
        return self.data


def make_archive(*, extra_members=(), project_version=VERSION):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        files = {
            f"{ROOT}/install.sh": b"#!/usr/bin/env bash\nexit 0\n",
            f"{ROOT}/pyproject.toml": (
                f'[project]\nname = "scheduled-brightness"\nversion = "{project_version}"\n'
            ).encode(),
            f"{ROOT}/scheduled_brightness/__init__.py": b'"""test package"""\n',
        }
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            member.mode = 0o755 if name.endswith("install.sh") else 0o644
            archive.addfile(member, io.BytesIO(data))
        for entry in extra_members:
            if isinstance(entry, tuple):
                member, content = entry
            else:
                member, content = entry, b""
            archive.addfile(
                member,
                io.BytesIO(content) if member.isfile() else None,
            )
    return buffer.getvalue()


def tar_entry(
    name,
    content=b"",
    *,
    mode=0o644,
    member_type=tarfile.REGTYPE,
    linkname=None,
):
    member = tarfile.TarInfo(name)
    member.type = member_type
    member.mode = mode
    member.size = len(content)
    if linkname is not None:
        member.linkname = linkname
    return member, content


def release_metadata(data: bytes, *, tag=None, draft=False, prerelease=False, digest=True):
    asset_name = f"scheduled-brightness-{VERSION}.tar.gz"
    asset = {
        "name": asset_name,
        "browser_download_url": (
            f"https://github.com/milan483/scheduled-brightness/releases/download/"
            f"v{VERSION}/{asset_name}"
        ),
        "size": len(data),
    }
    if digest:
        asset["digest"] = "sha256:" + hashlib.sha256(data).hexdigest()
    return {
        "tag_name": f"v{VERSION}" if tag is None else tag,
        "draft": draft,
        "prerelease": prerelease,
        "assets": [asset],
    }


class OnlineInstallerTests(unittest.TestCase):
    def _opener(self, metadata, archive):
        responses = [
            FakeResponse(
                json.dumps(metadata).encode(),
                f"https://api.github.com/repos/milan483/scheduled-brightness/releases/tags/v{VERSION}",
            ),
            FakeResponse(
                archive,
                "https://release-assets.githubusercontent.com/asset",
            ),
        ]
        requested = []

        def open_request(request, *, timeout):
            requested.append((request.full_url, timeout))
            return responses.pop(0)

        return open_request, requested

    def test_release_asset_is_exact_version_and_digest_pinned(self):
        data = make_archive()
        metadata = release_metadata(data)
        opener, requested = self._opener(metadata, data)

        url, digest, size = install_online._release_asset(VERSION, opener=opener)
        self.assertEqual(
            url,
            f"https://github.com/milan483/scheduled-brightness/releases/download/"
            f"v{VERSION}/scheduled-brightness-{VERSION}.tar.gz",
        )
        self.assertEqual(digest, hashlib.sha256(data).hexdigest())
        self.assertEqual(size, len(data))
        self.assertEqual(len(requested), 1)
        self.assertEqual(requested[0][1], install_online.HTTP_TIMEOUT_SECONDS)

    def test_invalid_versions_are_rejected_before_network_access(self):
        def unexpected(*_args, **_kwargs):
            self.fail("invalid version must not make a network request")

        for version in ("latest", "v9.8.7", "../9.8.7", "9.8"):
            with self.subTest(version=version):
                with self.assertRaises(install_online.BootstrapError):
                    install_online._release_asset(version, opener=unexpected)

    def test_api_redirect_to_unexpected_host_is_rejected(self):
        data = make_archive()
        metadata = release_metadata(data)
        response = FakeResponse(
            json.dumps(metadata).encode(),
            "https://unexpected.example/release-metadata",
        )
        with self.assertRaisesRegex(install_online.BootstrapError, "unexpected host"):
            install_online._release_asset(VERSION, opener=lambda *_args, **_kwargs: response)

    def test_unpublished_or_wrong_release_is_rejected(self):
        data = make_archive()
        for metadata in (
            release_metadata(data, tag="v1.0.0"),
            release_metadata(data, draft=True),
            release_metadata(data, prerelease=True),
            release_metadata(data, digest=False),
        ):
            with self.subTest(metadata=metadata):
                opener, _ = self._opener(metadata, data)
                with self.assertRaises(install_online.BootstrapError):
                    install_online._release_asset(VERSION, opener=opener)

    def test_download_must_match_release_size_and_sha256(self):
        data = make_archive()
        digest = hashlib.sha256(data).hexdigest()
        opener = lambda *_args, **_kwargs: FakeResponse(
            data,
            "https://release-assets.githubusercontent.com/asset",
        )
        self.assertEqual(
            install_online._download_verified_archive(
                "https://github.com/milan483/scheduled-brightness/releases/download/"
                f"v{VERSION}/scheduled-brightness-{VERSION}.tar.gz",
                digest,
                len(data),
                opener=opener,
            ),
            data,
        )
        with self.assertRaisesRegex(install_online.BootstrapError, "SHA-256"):
            install_online._download_verified_archive(
                "https://github.com/milan483/scheduled-brightness/releases/download/"
                f"v{VERSION}/scheduled-brightness-{VERSION}.tar.gz",
                "0" * 64,
                len(data),
                opener=opener,
            )
        with self.assertRaisesRegex(install_online.BootstrapError, "size"):
            install_online._download_verified_archive(
                "https://github.com/milan483/scheduled-brightness/releases/download/"
                f"v{VERSION}/scheduled-brightness-{VERSION}.tar.gz",
                digest,
                len(data) + 1,
                opener=opener,
            )

    def test_compressed_archive_expansion_is_bounded(self):
        expanded = gzip.compress(b"x" * (install_online.MAX_TAR_BYTES + 1))
        with self.assertRaisesRegex(install_online.BootstrapError, "expands beyond"):
            with TemporaryDirectory() as temporary:
                install_online._safe_extract_archive(
                    expanded,
                    VERSION,
                    Path(temporary),
                )

    def test_malformed_gzip_archive_is_rejected(self):
        with self.assertRaisesRegex(install_online.BootstrapError, "valid gzip tar"):
            with TemporaryDirectory() as temporary:
                install_online._safe_extract_archive(
                    b"not a gzip archive",
                    VERSION,
                    Path(temporary),
                )

    def test_archive_is_safely_extracted_and_project_version_checked(self):
        data = make_archive(
            extra_members=[
                tar_entry(
                    f"{ROOT}/empty-directory/",
                    mode=0o755,
                    member_type=tarfile.DIRTYPE,
                )
            ]
        )
        with TemporaryDirectory() as temporary:
            source = install_online._safe_extract_archive(data, VERSION, Path(temporary))
            self.assertEqual(source.name, ROOT)
            self.assertTrue((source / "install.sh").is_file())
            self.assertTrue((source / "scheduled_brightness" / "__init__.py").is_file())
            self.assertTrue((source / "empty-directory").is_dir())

    def test_archive_project_version_must_match_requested_release(self):
        data = make_archive(project_version="1.2.3")
        with self.assertRaisesRegex(install_online.BootstrapError, "identity or version"):
            with TemporaryDirectory() as temporary:
                install_online._safe_extract_archive(data, VERSION, Path(temporary))

    def test_archive_path_traversal_is_rejected(self):
        traversal = tarfile.TarInfo(f"{ROOT}/../outside")
        traversal.size = 0
        with self.assertRaisesRegex(install_online.BootstrapError, "path"):
            with TemporaryDirectory() as temporary:
                install_online._safe_extract_archive(
                    make_archive(extra_members=[traversal]),
                    VERSION,
                    Path(temporary),
                )

    def test_archive_symlinks_and_wrong_roots_are_rejected(self):
        link = tarfile.TarInfo(f"{ROOT}/scheduled_brightness/link")
        link.type = tarfile.SYMTYPE
        link.linkname = "../../outside"
        with self.assertRaisesRegex(install_online.BootstrapError, "link or special"):
            with TemporaryDirectory() as temporary:
                install_online._safe_extract_archive(
                    make_archive(extra_members=[link]),
                    VERSION,
                    Path(temporary),
                )

        wrong_root = tarfile.TarInfo("other-root/file")
        wrong_root.size = 0
        with self.assertRaisesRegex(install_online.BootstrapError, "versioned root"):
            with TemporaryDirectory() as temporary:
                install_online._safe_extract_archive(
                    make_archive(extra_members=[wrong_root]),
                    VERSION,
                    Path(temporary),
                )

    def test_archive_rejects_unsafe_paths_duplicates_links_modes_and_collisions(self):
        cases = (
            ("absolute path", [tar_entry("/tmp/outside")], "unsafe path"),
            ("backslash path", [tar_entry(f"{ROOT}\\outside")], "unsafe path"),
            ("duplicate path", [tar_entry(f"{ROOT}/install.sh")], "duplicate paths"),
            (
                "hard link",
                [
                    tar_entry(
                        f"{ROOT}/hard-link",
                        member_type=tarfile.LNKTYPE,
                        linkname=f"{ROOT}/install.sh",
                    )
                ],
                "link or special file",
            ),
            (
                "fifo",
                [tar_entry(f"{ROOT}/fifo", member_type=tarfile.FIFOTYPE)],
                "link or special file",
            ),
            ("setuid mode", [tar_entry(f"{ROOT}/setuid", mode=0o4755)], "unsafe file mode"),
            ("setgid mode", [tar_entry(f"{ROOT}/setgid", mode=0o2755)], "unsafe file mode"),
            (
                "file parent collision",
                [
                    tar_entry(f"{ROOT}/blocked"),
                    tar_entry(f"{ROOT}/blocked/child"),
                ],
                "file used as a parent directory",
            ),
            (
                "file parent collision with empty directory",
                [
                    tar_entry(f"{ROOT}/blocked"),
                    tar_entry(
                        f"{ROOT}/blocked/child/",
                        mode=0o755,
                        member_type=tarfile.DIRTYPE,
                    ),
                ],
                "file used as a parent directory",
            ),
        )
        for label, members, expected_error in cases:
            with self.subTest(case=label), TemporaryDirectory() as temporary:
                destination = Path(temporary) / "extracted"
                with self.assertRaisesRegex(install_online.BootstrapError, expected_error):
                    install_online._safe_extract_archive(
                        make_archive(extra_members=members),
                        VERSION,
                        destination,
                    )
                self.assertFalse(destination.exists())

    def test_archive_rejects_excessive_member_count_before_extraction(self):
        members = [
            tar_entry(f"{ROOT}/many/{index}", member_type=tarfile.DIRTYPE)
            for index in range(install_online.MAX_MEMBERS - 2)
        ]
        with TemporaryDirectory() as temporary:
            destination = Path(temporary) / "extracted"
            with self.assertRaisesRegex(install_online.BootstrapError, "too many entries"):
                install_online._safe_extract_archive(
                    make_archive(extra_members=members),
                    VERSION,
                    destination,
                )
            self.assertFalse(destination.exists())

    def test_archive_rejects_oversized_individual_file_before_extraction(self):
        member = tar_entry(
            f"{ROOT}/oversized.bin",
            b"x" * (install_online.MAX_MEMBER_BYTES + 1),
        )
        with TemporaryDirectory() as temporary:
            destination = Path(temporary) / "extracted"
            with self.assertRaisesRegex(install_online.BootstrapError, "oversized file"):
                install_online._safe_extract_archive(
                    make_archive(extra_members=[member]),
                    VERSION,
                    destination,
                )
            self.assertFalse(destination.exists())

    def test_archive_rejects_total_unpacked_size_before_extraction(self):
        members = [
            tar_entry(f"{ROOT}/payload-{index}.bin", b"x" * install_online.MAX_MEMBER_BYTES)
            for index in range(4)
        ]
        members.append(tar_entry(f"{ROOT}/payload-extra.bin", b"x"))
        with TemporaryDirectory() as temporary:
            destination = Path(temporary) / "extracted"
            with self.assertRaisesRegex(install_online.BootstrapError, "expands beyond"):
                install_online._safe_extract_archive(
                    make_archive(extra_members=members),
                    VERSION,
                    destination,
                )
            self.assertFalse(destination.exists())

    def test_main_verifies_then_runs_only_the_requested_release_installer(self):
        data = make_archive()
        opener, requested = self._opener(release_metadata(data), data)
        calls = []

        def runner(command, *, cwd, check):
            calls.append((command, Path(cwd), check))
            self.assertTrue((Path(cwd) / "install.sh").is_file())
            return subprocess.CompletedProcess(command, 0)

        result = install_online.main(
            ["--version", VERSION, "--yes", "--no-guided-setup"],
            opener=opener,
            runner=runner,
            output=io.StringIO(),
            error=io.StringIO(),
        )
        self.assertEqual(result, 0)
        self.assertEqual(len(requested), 2)
        self.assertEqual(len(calls), 1)
        command, cwd, check = calls[0]
        self.assertEqual(command[0:2], ["/bin/bash", str(cwd / "install.sh")])
        self.assertEqual(command[2:], ["--yes", "--no-guided-setup"])
        self.assertFalse(check)

    def test_unsupported_python_is_rejected_before_network_access(self):
        def unexpected(*_args, **_kwargs):
            self.fail("unsupported Python must not download anything")

        with patch("install_online.sys.version_info", (3, 10)):
            result = install_online.main(
                ["--version", VERSION],
                opener=unexpected,
                output=io.StringIO(),
                error=io.StringIO(),
            )
        self.assertEqual(result, 2)

    def test_root_execution_is_rejected_before_network_access(self):
        def unexpected(*_args, **_kwargs):
            self.fail("root invocation must not download anything")

        with patch("install_online.os.geteuid", return_value=0):
            result = install_online.main(
                ["--version", VERSION],
                opener=unexpected,
                output=io.StringIO(),
                error=io.StringIO(),
            )
        self.assertEqual(result, 2)


if __name__ == "__main__":
    unittest.main()

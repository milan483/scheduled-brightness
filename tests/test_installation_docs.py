from __future__ import annotations

import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]
DOCUMENTS = (ROOT / "README.md", ROOT / "docs" / "INSTALLATION.md")


def _manual_archive_install_blocks() -> list[tuple[Path, str]]:
    blocks: list[tuple[Path, str]] = []
    for document in DOCUMENTS:
        content = document.read_text(encoding="utf-8")
        for match in re.finditer(r"```sh\n(.*?)\n```", content, re.DOTALL):
            block = match.group(1)
            if "sha256sum --check" in block and "tar -xzf" in block:
                blocks.append((document, block))
    return blocks


def _execute_install_block(
    block: str,
    checksum_exit: int,
) -> tuple[subprocess.CompletedProcess[str], bool, bool]:
    with tempfile.TemporaryDirectory() as temporary:
        temp = Path(temporary)
        fake_bin = temp / "bin"
        fake_bin.mkdir()
        scripts = {
            "curl": "#!/bin/sh\nexit 0\n",
            "sha256sum": "#!/bin/sh\nexit \"$FAKE_CHECKSUM_EXIT\"\n",
            "tar": """#!/bin/sh
: > "$TEST_TMP/tar-ran"
root="${2%.tar.gz}"
mkdir -p "$TEST_TMP/$root"
cat > "$TEST_TMP/$root/install.sh" <<'EOF'
#!/bin/sh
: > "$TEST_TMP/install-ran"
EOF
chmod +x "$TEST_TMP/$root/install.sh"
""",
        }
        for name, content in scripts.items():
            script = fake_bin / name
            script.write_text(content, encoding="utf-8")
            script.chmod(0o755)

        environment = os.environ.copy()
        environment.update(
            {
                "PATH": f"{fake_bin}{os.pathsep}{os.defpath}",
                "TEST_TMP": str(temp),
                "FAKE_CHECKSUM_EXIT": str(checksum_exit),
            }
        )
        result = subprocess.run(
            ["/bin/sh", "-c", block],
            cwd=temp,
            env=environment,
            capture_output=True,
            text=True,
            check=False,
        )
        return (
            result,
            (temp / "tar-ran").is_file(),
            (temp / "install-ran").is_file(),
        )


class InstallationDocumentationTests(unittest.TestCase):
    def test_manual_archive_installation_stops_when_checksum_verification_fails(self):
        blocks = _manual_archive_install_blocks()
        self.assertEqual(
            len(blocks),
            3,
            "README and installation guide should cover all three manual archive flows",
        )

        for document, block in blocks:
            with self.subTest(document=document.relative_to(ROOT)):
                failed, tar_ran, installer_ran = _execute_install_block(block, 1)
                self.assertNotEqual(failed.returncode, 0)
                self.assertFalse(tar_ran)
                self.assertFalse(installer_ran)

                valid, tar_ran, installer_ran = _execute_install_block(block, 0)
                self.assertEqual(valid.returncode, 0, valid.stderr)
                self.assertTrue(tar_ran)
                self.assertTrue(installer_ran)


    def test_rate_limit_fallback_downloads_restrict_redirects_to_https(self):
        lines = (ROOT / "docs" / "INSTALLATION.md").read_text(
            encoding="utf-8"
        ).splitlines()
        section_start = lines.index("### GitHub API rate limits")
        section_end = next(
            (
                index
                for index in range(section_start + 1, len(lines))
                if lines[index].startswith("### ")
            ),
            len(lines),
        )
        commands = [
            shlex.split(line.strip())
            for line in lines[section_start + 1 : section_end]
            if line.strip().startswith("curl ")
        ]

        self.assertEqual(
            len(commands),
            2,
            "the rate-limit fallback should download the archive and sidecar",
        )
        for command in commands:
            with self.subTest(command=command):
                self.assertIn("--proto-redir", command)
                option_index = command.index("--proto-redir")
                self.assertEqual(command[option_index + 1], "=https")

if __name__ == "__main__":
    unittest.main()

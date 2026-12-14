"""Tests for preparing and extracting release changelogs."""

import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / ".github" / "scripts" / "release_changelog.py"


def run_changelog(action: str, tag: str, path: Path) -> subprocess.CompletedProcess[str]:
    """Run the release changelog command."""
    return subprocess.run(
        [sys.executable, str(SCRIPT), action, tag, str(path)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_prepare_and_extract_preserve_other_versions(tmp_path: Path) -> None:
    """Keep earlier releases while moving the new entries."""
    changelog = tmp_path / "changelog.md"
    changelog.write_text(
        "# Changelog\n\n## Unreleased\n\n### Fixed\n\n- Fix a bug.\n\n"
        "## 1.0.0 - 2026-01-01\n\n- Old change.\n",
        encoding="utf-8",
    )
    result = run_changelog("prepare", "v1.1.0", changelog)
    assert result.returncode == 0, result.stderr
    content = changelog.read_text(encoding="utf-8")
    assert "## Unreleased\n\n## 1.1.0 - " in content
    assert "- Fix a bug.\n\n## 1.0.0" in content
    assert "## 1.0.0 - 2026-01-01\n\n- Old change." in content
    result = run_changelog("extract", "v1.1.0", changelog)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "### Fixed\n\n- Fix a bug.\n"


def test_prepare_first_release_has_single_final_newline(tmp_path: Path) -> None:
    """Write a properly terminated changelog when there are no older releases."""
    changelog = tmp_path / "changelog.md"
    changelog.write_text(
        "# Changelog\n\n## Unreleased\n\n### Added\n\n- Entry.\n", encoding="utf-8"
    )
    result = run_changelog("prepare", "v1.0.0", changelog)
    assert result.returncode == 0, result.stderr
    assert changelog.read_text(encoding="utf-8").endswith("- Entry.\n")


@pytest.mark.parametrize(
    ("content", "tag"),
    [
        ("# Changelog\n\n## Unreleased\n", "v1.0.0"),
        ("# Changelog\n\n- Stray change.\n\n## Unreleased\n\n- Entry.\n", "v1.0.0"),
        ("## Unreleased\n\n- Entry.\n\n## 1.0.0 - 2026-01-01\n\n- Old.\n", "v1.0.0"),
        ("## Unreleased\n\n- Entry.\n\n## Unreleased\n\n- Other.\n", "v1.0.0"),
        ("## Unreleased\n\n- Entry.\n", "v1.0.0rc1"),
        ("## Unreleased\n\n- Entry.\n", "v01.0.0"),
        ("## Unreleased\n\n- Entry.\n", "v1.\u0662.0"),
    ],
)
def test_prepare_rejects_invalid_input_without_changing_file(
    tmp_path: Path, content: str, tag: str
) -> None:
    """Reject invalid changelogs and unsupported version tags."""
    changelog = tmp_path / "changelog.md"
    changelog.write_text(content, encoding="utf-8")
    result = run_changelog("prepare", tag, changelog)
    assert result.returncode != 0
    assert result.stderr
    assert changelog.read_text(encoding="utf-8") == content


def test_extract_rejects_missing_or_empty_section(tmp_path: Path) -> None:
    """Reject missing or empty version sections."""
    changelog = tmp_path / "changelog.md"
    changelog.write_text("## Unreleased\n\n## 1.0.0 - 2026-01-01\n\n### Fixed\n", encoding="utf-8")
    assert run_changelog("extract", "v1.0.0", changelog).returncode != 0
    assert run_changelog("extract", "v2.0.0", changelog).returncode != 0

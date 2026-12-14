"""Prepare and extract release changelog entries."""

import argparse
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

TAG = re.compile(r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
HEADING = re.compile(r"^## (.+)$", re.MULTILINE)


def section(changelog: str, heading: str) -> tuple[re.Match[str], int]:
    """Find exactly one top-level section and its end."""
    headings = list(HEADING.finditer(changelog))
    matches = [match for match in headings if match.group(1) == heading]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one '## {heading}' section.")
    match = matches[0]
    end = next(
        (other.start() for other in headings if other.start() > match.start()), len(changelog)
    )
    return match, end


def prepare(changelog: str, tag: str, date: str) -> str:
    """Move nonempty unreleased entries into a new version section."""
    match, end = section(changelog, "Unreleased")
    if re.search(r"^\s*[-*] ", changelog[: match.start()], re.MULTILINE):
        raise ValueError("Move changelog entries above Unreleased into that section.")
    version = tag[1:]
    if re.search(rf"^## {re.escape(version)}(?:\s|$)", changelog, re.MULTILINE):
        raise ValueError(f"Version {version} already exists in the changelog.")
    entries = changelog[match.end() : end].strip()
    if not re.search(r"^\s*[-*] \S", entries, re.MULTILINE):
        raise ValueError("Unreleased must contain at least one changelog entry.")
    separator = "\n\n" if end < len(changelog) else "\n"
    return (
        changelog[: match.start()]
        + f"## Unreleased\n\n## {version} - {date}\n\n{entries}{separator}"
        + changelog[end:]
    )


def extract(changelog: str, tag: str) -> str:
    """Extract the exact changelog section for a release tag."""
    version = tag[1:]
    headings = list(HEADING.finditer(changelog))
    matches = [
        match
        for match in headings
        if re.fullmatch(rf"{re.escape(version)} - \d{{4}}-\d{{2}}-\d{{2}}", match.group(1))
    ]
    if len(matches) != 1:
        raise ValueError(f"Expected exactly one dated section for {tag}.")
    match = matches[0]
    end = next(
        (other.start() for other in headings if other.start() > match.start()), len(changelog)
    )
    entries = changelog[match.end() : end].strip()
    if not re.search(r"^\s*[-*] \S", entries, re.MULTILINE):
        raise ValueError(f"Changelog section for {tag} has no entries.")
    return entries + "\n"


def main() -> None:
    """Run the release changelog command."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("prepare", "extract"))
    parser.add_argument("tag")
    parser.add_argument("changelog", type=Path)
    args = parser.parse_args()
    if not TAG.fullmatch(args.tag):
        parser.error("Tag must be a stable version of the form vX.Y.Z.")
    try:
        changelog = args.changelog.read_text(encoding="utf-8")
        if args.action == "prepare":
            date = datetime.now(timezone.utc).date().isoformat()
            args.changelog.write_text(prepare(changelog, args.tag, date), encoding="utf-8")
        else:
            sys.stdout.write(extract(changelog, args.tag))
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()

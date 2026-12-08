#!/usr/bin/env python3
"""
TaipanStack Version Bump Utility.
Enforces the custom rollover rule:
- Patch version increments up to 10 (e.g. 0.6.9 -> 0.6.10).
- At patch 10, rolls over to minor increment and resets patch to 0 (e.g. 0.6.10 -> 0.7.0).
"""

from __future__ import annotations

import argparse
import re
import sys
from datetime import date
from pathlib import Path

VERSION_PATTERN = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")


def calculate_next_version(current_version: str) -> str:
    """Calculate the next version string based on .10 rollover rule.

    Args:
        current_version: String version like '0.7.0' or 'v0.6.10'.

    Returns:
        New version string without 'v' prefix, e.g. '0.7.1' or '0.7.0'.

    Raises:
        ValueError: If current_version does not conform to x.y.z.
    """
    clean_version = current_version.strip()
    match = VERSION_PATTERN.match(clean_version)
    if not match:
        raise ValueError(
            f"Invalid version format: '{current_version}'. Expected format: [v]MAJOR.MINOR.PATCH"
        )

    major = int(match.group(1))
    minor = int(match.group(2))
    patch = int(match.group(3))

    if patch < 10:
        new_patch = patch + 1
        return f"{major}.{minor}.{new_patch}"
    else:
        new_minor = minor + 1
        return f"{major}.{new_minor}.0"


def get_current_project_version(root_dir: Path | None = None) -> str:
    """Read version directly from pyproject.toml."""
    if root_dir is None:
        root_dir = Path(__file__).resolve().parent.parent

    pyproject_file = root_dir / "pyproject.toml"
    if not pyproject_file.exists():
        raise FileNotFoundError(f"pyproject.toml not found in {root_dir}")

    content = pyproject_file.read_text(encoding="utf-8")
    match = re.search(r'(?m)^version\s*=\s*["\']([^"\']+)["\']', content)
    if not match:
        raise ValueError("Could not find 'version' field in pyproject.toml")
    return match.group(1)


def update_project_files(
    new_version: str, root_dir: Path | None = None, dry_run: bool = False
) -> None:
    """Update version in pyproject.toml, __init__.py, bootstrapper and docs.

    Also refreshes the README "What's New" heading, prepends the new
    version to docs/index.md and the MkDocs release nav, and creates the
    matching docs/releases/vX.Y.Z.md stub when it does not exist yet.
    """
    if root_dir is None:
        root_dir = Path(__file__).resolve().parent.parent

    pyproject_file = root_dir / "pyproject.toml"
    init_file = root_dir / "src" / "taipanstack" / "__init__.py"
    bootstrapper_file = root_dir / "taipanstack_bootstrapper.py"
    readme_file = root_dir / "README.md"
    index_file = root_dir / "docs" / "index.md"
    mkdocs_file = root_dir / "mkdocs.yml"
    release_file = root_dir / "docs" / "releases" / f"v{new_version}.md"

    # 1. Update pyproject.toml (and keep the old version for the changelog link)
    pyproject_content = pyproject_file.read_text(encoding="utf-8")
    old_match = re.search(r'(?m)^version\s*=\s*["\']([^"\']+)["\']', pyproject_content)
    if not old_match:
        raise ValueError("Could not find 'version' field in pyproject.toml")
    old_version = old_match.group(1)
    new_pyproject_content = re.sub(
        r'(?m)^version\s*=\s*["\'][^"\']+["\']',
        f'version = "{new_version}"',
        pyproject_content,
        count=1,
    )

    # 2. Update __init__.py
    init_content = init_file.read_text(encoding="utf-8")
    new_init_content = re.sub(
        r'(?m)^__version__\s*=\s*["\'][^"\']+["\']',
        f'__version__ = "{new_version}"',
        init_content,
        count=1,
    )

    # 3. Update the standalone bootstrapper
    bootstrapper_content = bootstrapper_file.read_text(encoding="utf-8")
    new_bootstrapper_content = re.sub(
        r'(?m)^__version__\s*=\s*["\'][^"\']+["\']',
        f'__version__ = "{new_version}"',
        bootstrapper_content,
        count=1,
    )

    # 4. Update the README "What's New" heading
    readme_content = readme_file.read_text(encoding="utf-8")
    new_readme_content = re.sub(
        r"(?m)^(### ✨ What's New in )v[\d.]+",
        rf"\g<1>v{new_version}",
        readme_content,
        count=1,
    )

    # 5. Prepend the new version section to docs/index.md
    index_content = index_file.read_text(encoding="utf-8")
    if f"### v{new_version}" not in index_content:
        new_index_content = index_content.replace(
            "## ✨ What's New\n",
            f"## ✨ What's New\n\n### v{new_version}\n\n"
            f"- See the [release notes](releases/v{new_version}.md) for details.\n",
            1,
        )
    else:
        new_index_content = index_content

    # 6. Add the new release to the MkDocs nav
    mkdocs_content = mkdocs_file.read_text(encoding="utf-8")
    nav_entry = f"      - v{new_version}: releases/v{new_version}.md\n"
    if nav_entry.strip() not in mkdocs_content:
        new_mkdocs_content = mkdocs_content.replace(
            "  - Release Notes:\n",
            f"  - Release Notes:\n{nav_entry}",
            1,
        )
    else:
        new_mkdocs_content = mkdocs_content

    # 7. Create the release notes stub when missing
    release_content = (
        f"# Release Notes — v{new_version}\n\n"
        f"**Release Date:** {date.today().isoformat()}\n\n"
        f"TaipanStack v{new_version} — see the full changelog below for details.\n\n"
        "---\n\n"
        "<!-- markdown-link-check-disable -->\n"
        f"**Full Changelog:** [v{old_version}...v{new_version}]"
        f"(https://github.com/gabrielima7/TaipanStack/compare/v{old_version}...v{new_version})\n"
        "<!-- markdown-link-check-enable -->\n"
    )

    updated_files = [
        pyproject_file,
        init_file,
        bootstrapper_file,
        readme_file,
        index_file,
        mkdocs_file,
    ]
    if not release_file.exists():
        updated_files.append(release_file)

    files = ", ".join(str(f) for f in updated_files)
    if dry_run:
        print(f"[DRY RUN] Would update {files} to version {new_version}")
        return

    pyproject_file.write_text(new_pyproject_content, encoding="utf-8")
    init_file.write_text(new_init_content, encoding="utf-8")
    bootstrapper_file.write_text(new_bootstrapper_content, encoding="utf-8")
    readme_file.write_text(new_readme_content, encoding="utf-8")
    index_file.write_text(new_index_content, encoding="utf-8")
    mkdocs_file.write_text(new_mkdocs_content, encoding="utf-8")
    if not release_file.exists():
        release_file.parent.mkdir(parents=True, exist_ok=True)
        release_file.write_text(release_content, encoding="utf-8")
    print(f"Updated {files} to version {new_version}")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="TaipanStack version bump tool with .10 rollover rule."
    )
    parser.add_argument(
        "--current",
        type=str,
        default=None,
        help="Specify current version explicitly instead of reading pyproject.toml",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Calculate and show next version without writing files",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write new version into project files and docs",
    )
    args = parser.parse_args()

    current_ver = args.current or get_current_project_version()
    next_ver = calculate_next_version(current_ver)

    if args.apply or args.dry_run:
        update_project_files(next_ver, dry_run=args.dry_run)
    else:
        print(next_ver)


if __name__ == "__main__":
    main()

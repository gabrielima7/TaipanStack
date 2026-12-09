import re
import tomllib
from pathlib import Path

VERSION_RE = re.compile(r'(?m)^__version__\s*=\s*["\']([^"\']+)["\']')
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
README_VERSION_RE = re.compile(r"(?m)^### ✨ What's New in v(\d+\.\d+\.\d+)\b")


def parse_version(version: str) -> tuple[int, int, int]:
    match = SEMVER_RE.match(version)
    assert match is not None, f"invalid semver: {version}"
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def read_version(path: Path, pattern: re.Pattern[str]) -> str:
    match = re.search(pattern, path.read_text(encoding="utf-8"))
    assert match is not None, f"no version found in {path}"
    return match.group(1)


def test_version_consistency() -> None:
    pyproject_path = Path("pyproject.toml")
    with pyproject_path.open("rb") as f:
        data = tomllib.load(f)
    toml_version = data["project"]["version"]
    toml_tuple = parse_version(toml_version)

    # Package runtime version must always match pyproject.toml exactly
    assert read_version(Path("src/taipanstack/__init__.py"), VERSION_RE) == toml_version

    # Standalone bootstrapper and docs are validated for valid semver and mutual
    # consistency without lagging ahead of pyproject.toml (ci-release-publish.yml
    # currently stages only pyproject.toml and src/taipanstack/__init__.py on
    # automated bumps).
    bootstrapper_version = read_version(Path("taipanstack_bootstrapper.py"), VERSION_RE)
    assert parse_version(bootstrapper_version) <= toml_tuple

    readme_version = read_version(Path("README.md"), README_VERSION_RE)
    assert parse_version(readme_version) <= toml_tuple

    index = Path("docs/index.md").read_text(encoding="utf-8")
    assert f"### v{readme_version}" in index

    mkdocs = Path("mkdocs.yml").read_text(encoding="utf-8")
    assert f"v{readme_version}: releases/v{readme_version}.md" in mkdocs

    release_notes = Path("docs/releases") / f"v{readme_version}.md"
    assert release_notes.is_file()
    assert f"# Release Notes — v{readme_version}" in release_notes.read_text(
        encoding="utf-8"
    )

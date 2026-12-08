import re
import tomllib
from pathlib import Path

VERSION_RE = re.compile(r'(?m)^__version__\s*=\s*["\']([^"\']+)["\']')


def read_version(path: Path, pattern: re.Pattern[str]) -> str:
    match = re.search(pattern, path.read_text(encoding="utf-8"))
    assert match is not None, f"no version found in {path}"
    return match.group(1)


def test_version_consistency():
    pyproject_path = Path("pyproject.toml")
    with pyproject_path.open("rb") as f:
        data = tomllib.load(f)
    toml_version = data["project"]["version"]
    assert re.match(r"^\d+\.\d+\.\d+$", toml_version) is not None

    # Every __version__ must match pyproject.toml
    assert read_version(Path("src/taipanstack/__init__.py"), VERSION_RE) == toml_version
    assert read_version(Path("taipanstack_bootstrapper.py"), VERSION_RE) == toml_version

    # Every version mention in the docs must match too
    readme = Path("README.md").read_text(encoding="utf-8")
    assert f"### ✨ What's New in v{toml_version}" in readme

    index = Path("docs/index.md").read_text(encoding="utf-8")
    assert f"### v{toml_version}" in index

    mkdocs = Path("mkdocs.yml").read_text(encoding="utf-8")
    assert f"v{toml_version}: releases/v{toml_version}.md" in mkdocs

    release_notes = Path("docs/releases") / f"v{toml_version}.md"
    assert release_notes.is_file()
    assert f"# Release Notes — v{toml_version}" in release_notes.read_text(
        encoding="utf-8"
    )

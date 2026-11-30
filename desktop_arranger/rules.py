"""Load and validate classification rules.

Rules are plain JSON. The bundled defaults are a starting point; users can
copy them, edit the categories/projects, and pass the copy with --config.
"""

from __future__ import annotations

import fnmatch
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import __version__

DEFAULT_RULES_PATH = Path(__file__).with_name("default_rules.json")
MARKER_FILENAME = ".desktop-arranger.json"


class ConfigError(ValueError):
    """The rules file is missing, malformed, or unsafe."""


@dataclass(frozen=True)
class Category:
    name: str
    extensions: tuple[str, ...]


@dataclass(frozen=True)
class Project:
    name: str
    keywords: tuple[str, ...]


@dataclass(frozen=True)
class Rules:
    version: int
    directories_category: str
    uncategorized_category: str
    ignore: tuple[str, ...]
    categories: tuple[Category, ...]
    projects: tuple[Project, ...]
    managed_marker: str = MARKER_FILENAME

    @classmethod
    def load(cls, path: Path | None = None) -> Rules:
        """Load rules from *path*, or the bundled defaults when path is None."""
        source = path or DEFAULT_RULES_PATH
        try:
            raw = json.loads(source.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise ConfigError(f"Rules file not found: {source}") from exc
        except OSError as exc:
            raise ConfigError(f"Could not read rules file {source}: {exc}") from exc
        except json.JSONDecodeError as exc:
            raise ConfigError(f"Invalid JSON in {source}: {exc}") from exc
        return cls.from_dict(raw, source)

    @classmethod
    def from_dict(cls, raw: Any, source: Any = "rules") -> Rules:
        if not isinstance(raw, dict):
            raise ConfigError(f"{source}: top level must be a JSON object")

        version = raw.get("version", 1)
        if not isinstance(version, int) or isinstance(version, bool):
            raise ConfigError(f"{source}: 'version' must be an integer")

        directories_category = _safe_name(
            raw.get("directories_category", "Folders"), "directories_category", source
        )
        uncategorized_category = _safe_name(
            raw.get("uncategorized_category", "Other"), "uncategorized_category", source
        )
        managed_marker = _safe_name(
            raw.get("managed_marker", MARKER_FILENAME), "managed_marker", source
        )
        if directories_category == uncategorized_category:
            raise ConfigError(
                f"{source}: directories_category and uncategorized_category must differ"
            )

        ignore = tuple(
            pattern
            for pattern in _string_list(raw.get("ignore", []), "ignore", source)
            if pattern.strip()
        )

        raw_categories = raw.get("categories")
        if not isinstance(raw_categories, list) or not raw_categories:
            raise ConfigError(f"{source}: 'categories' must be a non-empty list")

        categories: list[Category] = []
        seen_categories: set[str] = set()
        for index, item in enumerate(raw_categories):
            label = f"categories[{index}]"
            if not isinstance(item, dict):
                raise ConfigError(f"{source}: {label} must be an object")
            name = _safe_name(item.get("name"), f"{label}.name", source)
            if name in seen_categories:
                raise ConfigError(f"{source}: duplicate category name {name!r}")
            seen_categories.add(name)
            extensions = tuple(
                sorted(
                    {
                        _normalize_extension(value, f"{label}.extensions", source)
                        for value in _string_list(
                            item.get("extensions", []), f"{label}.extensions", source
                        )
                    }
                )
            )
            categories.append(Category(name=name, extensions=extensions))

        reserved_names = {c.name for c in categories} | {
            directories_category,
            uncategorized_category,
            managed_marker,
        }

        raw_projects = raw.get("projects", [])
        if not isinstance(raw_projects, list):
            raise ConfigError(f"{source}: 'projects' must be a list")

        projects: list[Project] = []
        seen_projects: set[str] = set()
        for index, item in enumerate(raw_projects):
            label = f"projects[{index}]"
            if not isinstance(item, dict):
                raise ConfigError(f"{source}: {label} must be an object")
            name = _safe_name(item.get("name"), f"{label}.name", source)
            if name in reserved_names:
                raise ConfigError(
                    f"{source}: project name {name!r} collides with a category or marker"
                )
            if name in seen_projects:
                raise ConfigError(f"{source}: duplicate project name {name!r}")
            seen_projects.add(name)
            keywords = tuple(
                keyword
                for keyword in (
                    _normalize_text(value)
                    for value in _string_list(item.get("keywords", []), f"{label}.keywords", source)
                )
                if keyword
            )
            if not keywords:
                raise ConfigError(f"{source}: {label} needs at least one keyword")
            projects.append(Project(name=name, keywords=keywords))

        return cls(
            version=version,
            directories_category=directories_category,
            uncategorized_category=uncategorized_category,
            ignore=ignore,
            categories=tuple(categories),
            projects=tuple(projects),
            managed_marker=managed_marker,
        )

    @property
    def root_names(self) -> set[str]:
        """Top-level folder names owned by the organizer."""
        return {category.name for category in self.categories} | {
            self.directories_category,
            self.uncategorized_category,
        }

    def category_for(self, name: str, *, is_dir: bool = False) -> str:
        if is_dir:
            return self.directories_category
        suffix = Path(name).suffix.casefold()
        for category in self.categories:
            if suffix in category.extensions:
                return category.name
        return self.uncategorized_category

    def project_for(self, name: str) -> str | None:
        """Return the best-matching project name, preferring the longest keyword."""
        haystack = _normalize_text(name)
        best_name: str | None = None
        best_length = 0
        for project in self.projects:
            for keyword in project.keywords:
                if len(keyword) > best_length and keyword in haystack:
                    best_name = project.name
                    best_length = len(keyword)
        return best_name

    def is_ignored(self, name: str) -> bool:
        folded = name.casefold()
        return any(fnmatch.fnmatchcase(folded, pattern.casefold()) for pattern in self.ignore)


def _normalize_text(value: str) -> str:
    """Case-fold and turn underscores/hyphens into spaces for keyword matching."""
    return " ".join(value.casefold().replace("_", " ").replace("-", " ").split())


def _normalize_extension(value: str, label: str, source: Any) -> str:
    extension = value.strip().casefold()
    if not extension:
        raise ConfigError(f"{source}: {label} contains an empty extension")
    if not extension.startswith("."):
        extension = "." + extension
    return extension


def _safe_name(value: Any, label: str, source: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{source}: {label} must be a non-empty string")
    name = value.strip()
    if name in {".", ".."} or "/" in name or "\\" in name or "\x00" in name:
        raise ConfigError(f"{source}: {label} is not a safe folder name: {name!r}")
    return name


def _string_list(value: Any, label: str, source: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"{source}: {label} must be a list of strings")
    return tuple(item.strip() for item in value)


__all__ = [
    "Category",
    "ConfigError",
    "DEFAULT_RULES_PATH",
    "MARKER_FILENAME",
    "Project",
    "Rules",
    "__version__",
]

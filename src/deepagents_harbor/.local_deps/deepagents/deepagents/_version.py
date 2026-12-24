from __future__ import annotations

import json
import logging
from functools import cache
from importlib.metadata import Distribution, distributions
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import url2pathname

from packaging.version import InvalidVersion, Version

logger = logging.getLogger(__name__)


__version__ = "0.7.6"  


def _distribution_name(dist: Distribution) -> str:

    try:
        name = dist.name
    except (AttributeError, KeyError, OSError, TypeError, ValueError):


        logger.debug("Could not read distribution name; skipping", exc_info=True)
        return ""
    if not isinstance(name, str):


        return ""
    return name.lower().replace("_", "-")


def _read_direct_url(dist: Distribution) -> dict[str, object] | None:

    try:
        raw = dist.read_text("direct_url.json")
    except (OSError, TypeError, ValueError):


        logger.debug("Could not read direct_url.json", exc_info=True)
        return None
    if not raw:


        return None
    try:
        data = json.loads(raw)
    except (RecursionError, ValueError):


        logger.debug("Malformed direct_url.json", exc_info=True)
        return None
    return data if isinstance(data, dict) else None


def _file_url_to_path(url: str) -> Path | None:

    try:
        parsed = urlparse(url)
    except ValueError:
        logger.debug("Unparseable direct_url.json url", exc_info=True)
        return None
    if parsed.scheme != "file":
        return None
    path = url2pathname(parsed.path)
    if parsed.netloc and parsed.netloc != "localhost":

        path = f"//{parsed.netloc}{path}"
    return Path(path)


def _editable_source_root(dist: Distribution) -> Path | None:

    data = _read_direct_url(dist)
    if data is None:
        return None
    dir_info = data.get("dir_info")
    if not isinstance(dir_info, dict) or dir_info.get("editable") is not True:
        return None
    url = data.get("url")
    if not isinstance(url, str):
        return None
    return _file_url_to_path(url)


def _running_package_root() -> Path | None:

    try:
        return Path(__file__).resolve().parent
    except (NameError, OSError, ValueError):
        logger.debug("Could not locate the running deepagents package", exc_info=True)
        return None


def _is_under(root: Path, candidate: Path) -> bool:

    try:
        resolved = root.resolve()
    except OSError:
        logger.debug("Could not resolve editable source root", exc_info=True)
        return False
    return resolved == candidate or resolved in candidate.parents


def _is_editable_install() -> bool:

    package_root = _running_package_root()
    if package_root is None:


        return False
    try:
        for dist in distributions():
            if _distribution_name(dist) != "deepagents":
                continue
            source_root = _editable_source_root(dist)
            if source_root is not None and _is_under(source_root, package_root):
                return True
    except (OSError, TypeError, ValueError):


        logger.debug(
            "Stopped scanning installed distributions for PEP 610 metadata",
            exc_info=True,
        )
    return False


def _with_editable_local_version(value: str) -> str:

    try:
        parsed = Version(value)
    except InvalidVersion:
        return value
    local = f"{parsed.local}.editable" if parsed.local else "editable"
    return f"{parsed.public}+{local}"


@cache
def _lc_version() -> str:

    if _is_editable_install():
        return _with_editable_local_version(__version__)
    return __version__

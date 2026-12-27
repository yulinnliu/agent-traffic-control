"""The content repository: the Git repository `atc` reads delivered content from (docs/LAYOUT.md § The manifest).

With `governance_checkout` in `workspace.yaml`, it is that checkout: its Git objects, never its working tree,
so the branch it is on and its uncommitted changes do not matter and nothing needs a network. Otherwise it is
the bare cache `<ATC home>/content/<owner>/<repo>.git` of `governance_source`, cloned once and fetched on use.
Either way a revision names the same tree, so the SHA is the integrity check.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import cli_conventions
import workspace_files

GOVERNANCE_CHECKOUT = "governance_checkout"
CONTENT = "content"
_FETCHED: set[str] = set()


class ContentError(ValueError):
    """No content repository can be used; ``token`` names why."""

    def __init__(self, token: str, detail: str):
        super().__init__(f"{token} {detail}")
        self.token = token
        self.detail = detail


def _git(*args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("GIT_")}
    env.update(GIT_TERMINAL_PROMPT="0", LC_ALL="C")
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                          errors="replace", env=env, check=False)


def workspace_doc(root: Path) -> dict:
    """``workspace.yaml`` of the workspace directory ``root`` as a mapping; empty when it cannot be used."""
    return workspace_files.map_or_empty(root / "workspace.yaml")


def governance_checkout(root: Path) -> Path | None:
    """The checkout `governance_checkout` names, resolved against the workspace directory; None when unset."""
    value = workspace_doc(root).get(GOVERNANCE_CHECKOUT)
    if not isinstance(value, str) or not value.strip():
        return None
    return (root / value).resolve()


def same(a: Path, b: Path) -> bool:
    return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def invalid_checkout(checkout: Path | str, message: str) -> cli_conventions.Refusal:
    """The refusal of a `governance_checkout` that is not the top of a Git checkout, with Git's message if any."""
    return cli_conventions.Refusal(
        "GOVERNANCE_CHECKOUT_INVALID",
        f"governance_checkout {checkout} is not the top of a Git checkout" + (f" ({message})" if message else ""),
        cli_conventions.GOVERNANCE_CHECKOUT_HINT)


def is_workspace_checkout(root: Path) -> bool:
    """Whether the workspace directory is itself the governance checkout (`governance_checkout: .`)."""
    checkout = governance_checkout(root)
    return checkout is not None and same(checkout, root.resolve())


def source(root: Path) -> str | None:
    value = workspace_doc(root).get("governance_source")
    return value if isinstance(value, str) and value.count("/") == 1 and "<" not in value else None


def remote_url(name: str) -> str:
    return f"https://github.com/{name}.git"


def cache_dir(name: str, environ: dict[str, str] | None = None) -> Path:
    from atc_testkit.locations import atc_home
    owner, repo = name.split("/")
    return atc_home(environ) / CONTENT / owner / f"{repo}.git"


def holds_governance(root: Path) -> bool:
    """Whether ``root`` is the top of a Git checkout carrying `atc-manifest.yaml`: the governance repository."""
    import manifest
    if not manifest.present(root):
        return False
    found = _git("-C", str(root), "rev-parse", "--show-toplevel")
    return found.returncode == 0 and same(Path(found.stdout.strip()), root.resolve())


def repository(root: Path, environ: dict[str, str] | None = None, *, fetch: bool = True) -> Path:
    """The content repository of the workspace at ``root``; the cache is fetched once per process, and with
    ``fetch`` false only read: a missing cache is ``CONTENT_CACHE_MISSING``. A workspace directory that is a
    checkout of the governance repository without `governance_checkout` is ``GOVERNANCE_CHECKOUT_UNSET``: its
    content comes from that checkout, never from a cache of origin."""
    checkout = governance_checkout(root)
    if checkout is not None:
        found = _git("-C", str(checkout), "rev-parse", "--show-toplevel") if checkout.is_dir() else None
        if found is None or found.returncode or not same(Path(found.stdout.strip()), checkout):
            message = "" if found is None else " ".join(found.stderr.split())
            raise ContentError("GOVERNANCE_CHECKOUT_INVALID", invalid_checkout(checkout, message).detail)
        return checkout
    if holds_governance(root):
        raise ContentError("GOVERNANCE_CHECKOUT_UNSET", f"{root} is a checkout of the governance repository but "
                                                        "workspace.yaml has no governance_checkout")
    name = source(root)
    if name is None:
        raise ContentError("CONTENT_SOURCE_UNKNOWN", "workspace.yaml names neither governance_checkout nor an "
                                                     "<owner>/<repo> governance_source")
    cache = cache_dir(name, environ)
    key = os.path.normcase(str(cache))
    if key in _FETCHED:
        return cache
    if not fetch:
        if not (cache / "HEAD").is_file():
            raise ContentError("CONTENT_CACHE_MISSING", f"{cache} has not been fetched")
        return cache
    if not (cache / "HEAD").is_file():
        cache.parent.mkdir(parents=True, exist_ok=True)
        done = _git("clone", "--bare", "--filter=blob:none", "--quiet", remote_url(name), str(cache))
    else:
        done = _git("-C", str(cache), "fetch", "--quiet", "--tags", "--force", "origin",
                    "+refs/heads/main:refs/heads/main")
    if done.returncode:
        raise ContentError("CONTENT_FETCH_FAILED", f"{remote_url(name)} into {cache}: "
                                                   f"{(done.stderr or done.stdout).strip()}")
    _FETCHED.add(key)
    return cache

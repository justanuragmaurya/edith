"""Git worktree helpers so each coding agent works in isolation."""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

logger = logging.getLogger(__name__)


async def _run_git(cwd: Path, *args: str) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    out, err = await proc.communicate()
    return proc.returncode or 0, out.decode("utf-8", errors="replace"), err.decode("utf-8", errors="replace")


async def is_git_repo(path: Path) -> bool:
    if not path.exists():
        return False
    code, _, _ = await _run_git(path, "rev-parse", "--is-inside-work-tree")
    return code == 0


async def create_worktree(
    repo_path: Path,
    workspaces_root: Path,
    agent_name: str,
    base_branch: str = "main",
) -> Path:
    """Create a git worktree at <workspaces_root>/<agent_name> on branch agent/<agent_name>."""
    if not await is_git_repo(repo_path):
        # Fallback for non-git project folders: run in the folder itself
        logger.info("Repo %s is not a git repository; using directory directly", repo_path)
        return repo_path

    workspaces_root.mkdir(parents=True, exist_ok=True)
    target = workspaces_root / agent_name
    branch = f"agent/{agent_name}"

    if target.exists():
        return target

    code, _, err = await _run_git(
        repo_path, "worktree", "add", str(target), "-b", branch, base_branch
    )
    if code != 0:
        # Retry from HEAD if base_branch doesn't exist
        code2, _, err2 = await _run_git(
            repo_path, "worktree", "add", str(target), "-b", branch
        )
        if code2 != 0:
            raise RuntimeError(f"Failed to create git worktree: {err.strip()} / {err2.strip()}")
    return target


async def get_worktree_diff(worktree_path: Path) -> str:
    if not await is_git_repo(worktree_path):
        return ""
    _, out, _ = await _run_git(worktree_path, "diff", "HEAD")
    return out


async def remove_worktree(repo_path: Path, worktree_path: Path) -> None:
    if not await is_git_repo(repo_path):
        return
    await _run_git(repo_path, "worktree", "remove", "--force", str(worktree_path))

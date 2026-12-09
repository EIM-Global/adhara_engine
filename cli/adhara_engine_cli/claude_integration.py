"""Install the Adhara Engine skills for Claude Code and register the MCP server."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

SKILLS_SRC = Path(__file__).parent / "skills"


def mcp_command(profile: str | None = None) -> list[str]:
    exe = shutil.which("adhara-engine") or "adhara-engine"
    cmd = [exe]
    if profile:
        cmd += ["--profile", profile]
    return cmd + ["mcp"]


def mcp_json(profile: str | None = None) -> dict:
    """Config block for MCP clients that read JSON (Claude Desktop, Cursor, .mcp.json)."""
    cmd = mcp_command(profile)
    return {"mcpServers": {"adhara-engine": {"command": cmd[0], "args": cmd[1:]}}}


def install(project: Path | None = None, register_mcp: bool = True,
            profile: str | None = None) -> dict:
    """Copy skills to ~/.claude/skills (or PROJECT/.claude/skills) and run `claude mcp add`.

    Returns {"skills": [...], "skills_dir": str, "mcp": "registered"|"skipped"|"failed"|"no-claude",
             "mcp_command": str, "mcp_error": str|None}.
    """
    dest = (project / ".claude" / "skills") if project else Path.home() / ".claude" / "skills"
    dest.mkdir(parents=True, exist_ok=True)
    installed = []
    for skill in sorted(p for p in SKILLS_SRC.iterdir() if (p / "SKILL.md").is_file()):
        target = dest / skill.name
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.exists():
            shutil.rmtree(target)
        shutil.copytree(skill, target)
        installed.append(skill.name)

    add = ["claude", "mcp", "add", "adhara-engine", "--scope", "project" if project else "user",
           "--", *mcp_command(profile)]
    result = {"skills": installed, "skills_dir": str(dest), "mcp": "skipped",
              "mcp_command": " ".join(add), "mcp_error": None}
    if not register_mcp:
        return result
    if not shutil.which("claude"):
        result["mcp"] = "no-claude"
        return result
    # Replace an existing registration so the command/profile are current.
    subprocess.run(["claude", "mcp", "remove", "adhara-engine", "--scope",
                    "project" if project else "user"],
                   cwd=str(project) if project else None, capture_output=True, text=True)
    r = subprocess.run(add, cwd=str(project) if project else None, capture_output=True, text=True)
    if r.returncode == 0:
        result["mcp"] = "registered"
    else:
        result["mcp"] = "failed"
        result["mcp_error"] = (r.stderr or r.stdout).strip()
    return result

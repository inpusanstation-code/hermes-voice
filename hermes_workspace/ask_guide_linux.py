"""Linux counterpart of ask_guide.ps1 (skill 'ask-claude-new-guide'): ask Claude for a new step-by-step PC guide.

  python3 ask_guide_linux.py -Problem "사용자가 말한 문제" [-Tried "해 본 것"] [-Details "출력"]

Reuses guide_server.py from the Windows partition (drafts and ask_log stay shared with Windows) and swaps only the
Windows-specific parts: the claude binary, where worked guides are saved, and the rules (Omarchy + bash, not
Windows + PowerShell). GUIDE_SERVER overrides the guide_server.py path.
"""
import argparse
import os
import shutil
import sys
from pathlib import Path

GUIDE_SERVER = Path(os.environ.get("GUIDE_SERVER") or
                    "/mnt/windows/Users/incho/Documents/claude code/new-model/guide_server.py")
HERMES = Path(os.environ.get("HERMES_HOME") or Path.home() / ".hermes")

RULES = """You write short repair/how-to guides for a small local AI model that operates a Linux PC
(Omarchy: Arch Linux + Hyprland, Wayland, PipeWire) through a bash terminal tool. The model follows steps literally and
cannot reason much, so:
- Output ONLY the raw skill file text: no ``` fence around the whole file, no notes before or after it.
  It starts with YAML front matter (name: kebab-case English, description: one Korean line naming the
  symptom or task so the model can match it later, version: 1.0.0, platforms: [linux]) then the guide body.
- Body: numbered steps. One bash command per step in a code block, then "결과:" what output means
  success and which step to go to otherwise. Prefer Omarchy/Arch tools: pacman/yay, systemctl (--user), journalctl,
  hyprctl, wpctl, nmcli, omarchy-* commands. No sudo inside pipes.
- A helper already exists: python3 /home/dan/Hermes_Workspace/pc_helper_linux.py
  -Mode sysinfo|topmem|tabs|apps|games|open|find|close -Name "<app>"
- Any step that deletes, uninstalls, changes settings or config files, restarts services, or needs sudo
  starts with "⚠ 사용자에게 먼저 묻기:" and the exact question to ask.
- End with "멈출 때:" when to stop and tell the user (and what to tell them).
- Korean for explanations, at most about 40 lines. No speculation beyond what the details support; if the
  details are not enough, make step 1 the command that collects what is missing."""


def claude_binary() -> str:
    """The gateway's systemd PATH has no mise, so look in the usual install places too."""
    for c in (shutil.which("claude"), Path.home() / ".local/share/mise/installs/claude/latest/claude",
              Path.home() / ".local/bin/claude", Path.home() / ".claude/local/claude"):
        if c and Path(c).is_file() and os.access(c, os.X_OK):
            return str(c)
    return "claude"


def _stub_fastmcp() -> None:
    """guide_server.py imports FastMCP for its MCP server mode, which this script never uses. Pythons without
    `mcp.server.fastmcp` get a stand-in whose decorators leave the functions as they are."""
    try:
        import mcp.server.fastmcp  # noqa: F401
        return
    except ImportError:
        pass
    import types

    class FastMCP:
        def __init__(self, *a, **k):
            pass

        def tool(self, *a, **k):
            return lambda f: f

        def run(self, *a, **k):
            raise SystemExit("MCP server mode is not available here")

    for name in ("mcp", "mcp.server"):
        sys.modules.setdefault(name, types.ModuleType(name))
    mod = types.ModuleType("mcp.server.fastmcp")
    mod.FastMCP = FastMCP
    sys.modules["mcp.server.fastmcp"] = mod


def main() -> int:
    ap = argparse.ArgumentParser(add_help=False)
    for opt in ("Problem", "Tried", "Details"):
        ap.add_argument(f"-{opt}", f"--{opt.lower()}", dest=opt.lower(), default="")
    a, _ = ap.parse_known_args()
    sys.stdout.reconfigure(encoding="utf-8")
    if not a.problem:
        print("Problem is empty: pass -Problem with the user's words.")
        return 1
    if not GUIDE_SERVER.exists():
        print("가이드를 받지 못했다(guide_server.py가 없음: 윈도우 파티션이 /mnt/windows에 마운트돼 있지 않다). "
              "사용자에게 지금은 가이드를 못 받았다고 짧게 알려라.")
        return 1
    sys.path.insert(0, str(GUIDE_SERVER.parent))
    _stub_fastmcp()
    import guide_server as gs
    gs.CLAUDE = Path(claude_binary())
    gs.SKILLS = HERMES / "skills" / "guides"
    gs.RULES = RULES
    gs.TIMEOUT = 150                              # shorter than Hermes' terminal limit
    recent = gs.pending(10)                       # same problem asked <10 min ago without a result: don't ask again
    if recent and (gs.DRAFTS / f"{recent['name']}.md").exists() and gs.same_problem(recent.get("problem", ""), a.problem):
        out = (f"이미 받은 가이드다(다시 묻지 않았다).\nguide name: {recent['name']}\n\n"
               + (gs.DRAFTS / f"{recent['name']}.md").read_text(encoding="utf-8"))
    else:
        out = gs.ask_claude(a.problem, a.tried, a.details)
    if "guide name:" in out:
        out += ("\n\n[다음: 위 가이드의 1단계 명령을 그대로 terminal로 실행하라. ⚠ 단계는 먼저 사용자에게 물어라. "
                "ask_guide_linux.py는 다시 부르지 마라.]")
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())

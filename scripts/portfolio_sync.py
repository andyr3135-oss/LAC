"""Publish committed LAC changes and a limited public summary from this workstation."""
import json
import os
from pathlib import Path
import subprocess

ROOT = Path.home()
DATA = ROOT / "Portfolio-Data"
SOURCE = ROOT / ".local/share/lac-git"
AREAS = {"web": "웹 콘솔", "core": "관리 기능", "tests": "테스트", "tui": "TUI",
         "scripts": "운영 자동화", "docs": "문서"}


def git(repo, *args):
    command = ["git", "--git-dir", str(SOURCE)] if repo == SOURCE else ["git", "-C", str(repo)]
    return subprocess.check_output(command + list(args), text=True, timeout=90).strip()


def sync():
    for repo, name in [(SOURCE, "LAC"), (DATA, "Portfolio-Data")]:
        expected = f"https://github.com/andyr3135-oss/{name}.git"
        if git(repo, "remote", "get-url", "--push", "origin") != expected:
            raise RuntimeError("Unexpected push destination")
    base = git(SOURCE, "rev-parse", "refs/remotes/origin/main")
    tip = base
    pending = git(SOURCE, "rev-list", "--reverse", base + "..refs/heads/main")
    for sha in pending.splitlines():
        # A push includes all ancestors. Never publish an incomplete parent or merge.
        if git(SOURCE, "show", "-s", "--format=%P", sha) != tip:
            break
        if not git(SOURCE, "show", "-s", "--format=%(trailers:key=Portfolio,valueonly)", sha):
            break
        tip = sha
    origin = git(DATA, "rev-parse", "refs/remotes/origin/main")
    if tip == base and git(DATA, "rev-parse", "refs/heads/main") == origin:
        published = json.loads(git(DATA, "show", origin + ":timeline.json"))
        if any(e.get("project") == "lac" and e.get("commit") == tip for e in published):
            return
    git(SOURCE, "push", "origin", tip + ":refs/heads/main")
    if git(DATA, "branch", "--show-current") != "main" or git(DATA, "status", "--porcelain"):
        raise RuntimeError("Portfolio-Data must be clean and on main")
    git(DATA, "pull", "--ff-only", "origin", "main")
    timeline = DATA / "timeline.json"
    entries = json.loads(timeline.read_text())
    last = next((e["commit"] for e in entries if e.get("project") == "lac" and e.get("commit")), None)
    if last:
        git(SOURCE, "merge-base", "--is-ancestor", last, tip)
    revisions = f"{last}..{tip}" if last else tip
    for sha in git(SOURCE, "rev-list", "--first-parent", "--reverse", revisions).splitlines():
        paths = git(SOURCE, "diff-tree", "--root", "--first-parent", "-m", "--no-commit-id",
                    "--name-only", "-r", sha).splitlines()
        areas = sorted({AREAS.get(p.split("/")[0], "프로젝트 구성") for p in paths})
        title = git(SOURCE, "show", "-s", "--format=%(trailers:key=Portfolio,valueonly)", sha)
        entries.insert(0, {
            "project": "lac", "recorded_on": git(SOURCE, "show", "-s", "--format=%cs", sha),
            "commit": sha, "title": title or "LAC 개발 기록 " + sha[:8],
            "change": ", ".join(areas) + f" 관련 파일 {len(set(paths))}개 변경",
            "verification": "검증 결과 별도 확인 필요"
        })
    if tip != last:
        temp = timeline.with_suffix(".json.tmp")
        temp.write_text(json.dumps(entries, ensure_ascii=False, indent=2) + "\n")
        os.replace(temp, timeline)
        git(DATA, "commit", "--only", "-m", "Update LAC timeline " + tip[:8], "--", "timeline.json")
    git(DATA, "push", "origin", "main")


if __name__ == "__main__":
    sync()

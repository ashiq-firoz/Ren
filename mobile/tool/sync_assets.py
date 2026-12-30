"""Copy the app catalog and Ren's skill set into the Flutter app's assets (run from the repo root).

    backend/.venv/Scripts/python.exe mobile/tool/sync_assets.py

The app is standalone: it never calls the Agent World backend. These files are *copies* — the app reads only
mobile/assets/. Re-run this after changing the catalog or Ren's skills/specialists to bring them over.
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
ASSETS = ROOT / "mobile" / "assets"
sys.path.insert(0, str(ROOT / "backend"))

from app.agents.defaults import BUSINESS_AGENTS, PERSONAL_AGENTS  # noqa: E402
from app.skills.builtin import SKILLS  # noqa: E402

# Ren's server tools → what the phone agent uses instead (the skills were written for Ren's tool groups).
TOOL_MAP = {
    "search": "web_search / web_read", "browser": "web_read or the agent browser (browser_open/read)",
    "rag": "recall_memory and list_notes/read_note", "documents": "save_note (Markdown)",
    "sheets": "save_note with a Markdown table", "pdf": "web_read", "filesystem": "save_note / read_note",
    "email": "Outlook / Gmail in the browser or the user's mail app (no inbox API on the phone)",
    "calendar": "schedule_reminder (no calendar API on the phone)", "audio": "the meeting listener transcript",
    "pm": "save_note with a checklist", "memory": "recall_memory / remember", "artifacts": "save_note",
    "code": "reasoning only (no code execution on the phone)", "shell": "not available on the phone",
    "data": "calculate and Markdown tables", "analytics": "calculate", "agents": "not needed (one agent)",
}
SKIP_SPECIALISTS = {"fund-manager"}  # depends on Ren's server-side market-data and math tools


def main() -> None:
    (ASSETS / "catalog").mkdir(parents=True, exist_ok=True)
    (ASSETS / "ren").mkdir(parents=True, exist_ok=True)
    for f in (ROOT / "backend" / "app" / "personal" / "catalog").glob("*.json"):
        shutil.copyfile(f, ASSETS / "catalog" / f.name)
    skills = [{
        "slug": s["slug"], "name": s["name"], "category": s["category"], "description": s["description"],
        "specialist": s.get("agent"), "inputs": s.get("inputs", []), "instructions": s["instructions"],
        "ren_tools": s.get("tool_groups", []),
        "phone_tools": sorted({TOOL_MAP[g] for g in s.get("tool_groups", []) if g in TOOL_MAP}),
    } for s in SKILLS]
    by_slug = {a["slug"]: a for a in BUSINESS_AGENTS}
    specialists = []
    for a in PERSONAL_AGENTS + [by_slug["operations-manager"], by_slug["legal-reviewer"],
                                by_slug["finance-analyst"], by_slug["sales-specialist"]]:
        if a["slug"] in SKIP_SPECIALISTS or any(x["slug"] == a["slug"] for x in specialists):
            continue
        specialists.append({"slug": a["slug"], "name": a["name"], "role": a["role"],
                            "description": a["description"], "prompt": a["system_prompt"]})
    meta = {"source": "Ren by f69 Labs (backend/app/skills/builtin.py, backend/app/agents/defaults.py)",
            "copied_by": "mobile/tool/sync_assets.py"}
    (ASSETS / "ren" / "skills.json").write_text(json.dumps({**meta, "skills": skills}, indent=1, ensure_ascii=False),
                                               encoding="utf-8", newline="\n")
    (ASSETS / "ren" / "specialists.json").write_text(
        json.dumps({**meta, "specialists": specialists}, indent=1, ensure_ascii=False), encoding="utf-8", newline="\n")
    print(f"catalog: {len(list((ASSETS / 'catalog').glob('*.json')))} files · skills: {len(skills)} · "
          f"specialists: {len(specialists)}")


if __name__ == "__main__":
    main()

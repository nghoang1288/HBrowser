"""Plugin/Skill discovery registry for built-in and custom drop-in warm-up skills."""
from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys
from typing import Dict, List, Optional, Set

from .models import SkillManifest
from .skills.base import BaseWarmupSkill


class SkillRegistry:
    """Discovers and loads warm-up platform skill plugins from built-in and custom directories."""

    def __init__(
        self,
        builtin_dir: Optional[Path] = None,
        custom_dir: Optional[Path] = None,
    ) -> None:
        engine_dir = Path(__file__).resolve().parent
        repo_root = engine_dir.parent.parent
        self.builtin_dir = builtin_dir or (engine_dir / "skills")
        self.custom_dir = custom_dir or (repo_root / "portable-data" / "publisher" / "warmup_skills")
        self._skills_by_id: Dict[str, BaseWarmupSkill] = {}
        self._skills_by_platform: Dict[str, BaseWarmupSkill] = {}

    def discover(self, disabled_skill_ids: Optional[Set[str]] = None) -> None:
        disabled = {s.strip().lower() for s in (disabled_skill_ids or set()) if s.strip()}
        self._skills_by_id.clear()
        self._skills_by_platform.clear()

        for source, root in (("builtin", self.builtin_dir), ("custom", self.custom_dir)):
            if not root.is_dir():
                continue
            for folder in sorted(root.iterdir()):
                if not folder.is_dir() or folder.name.startswith(("__", ".")):
                    continue
                manifest_path = folder / "skill.json"
                code_path = folder / "skill.py"
                if not manifest_path.is_file() or not code_path.is_file():
                    continue
                try:
                    raw = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
                    skill_id = str(raw.get("id") or folder.name).strip()
                    platform = str(raw.get("platform") or "").strip().lower()
                    if not skill_id or not platform:
                        continue
                    manifest = SkillManifest(
                        id=skill_id,
                        name=str(raw.get("name") or skill_id).strip(),
                        version=str(raw.get("version") or "1.0.0").strip(),
                        platform=platform,
                        description=str(raw.get("description") or "").strip(),
                        capabilities=[str(c).strip() for c in (raw.get("capabilities") or []) if str(c).strip()],
                        author=str(raw.get("author") or ("Custom" if source == "custom" else "HBrowser")).strip(),
                        source=source,
                        path=str(folder),
                        enabled=skill_id.lower() not in disabled,
                    )
                    skill_obj = self._load_skill_class(code_path, manifest)
                    self._skills_by_id[skill_id.lower()] = skill_obj
                    self._skills_by_platform[platform] = skill_obj
                except Exception:
                    continue

    @staticmethod
    def _load_skill_class(code_path: Path, manifest: SkillManifest) -> BaseWarmupSkill:
        mod_name = f"warmup_skill_{manifest.source}_{manifest.id}"
        spec = importlib.util.spec_from_file_location(mod_name, str(code_path))
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Cannot load skill module at {code_path}")
        mod = importlib.util.module_from_spec(spec)
        sys.modules[mod_name] = mod
        spec.loader.exec_module(mod)
        skill_cls = getattr(mod, "Skill", None)
        if skill_cls is None or not issubclass(skill_cls, BaseWarmupSkill):
            raise RuntimeError(f"{code_path} must define class Skill(BaseWarmupSkill)")
        return skill_cls(manifest)

    def list_manifests(self, disabled_skill_ids: Optional[Set[str]] = None) -> List[SkillManifest]:
        self.discover(disabled_skill_ids=disabled_skill_ids)
        return [sk.manifest for sk in self._skills_by_id.values()]

    def get_skill_for_platform(
        self,
        platform: str,
        disabled_skill_ids: Optional[Set[str]] = None,
    ) -> Optional[BaseWarmupSkill]:
        if not self._skills_by_platform:
            self.discover(disabled_skill_ids=disabled_skill_ids)
        sk = self._skills_by_platform.get(platform.strip().lower())
        if sk is None or not sk.manifest.enabled:
            return None
        if disabled_skill_ids:
            disabled = {s.strip().lower() for s in disabled_skill_ids if s.strip()}
            if sk.manifest.id.lower() in disabled:
                return None
        return sk

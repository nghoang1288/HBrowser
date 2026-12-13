# Warm-up & Niche Feed Skills (Plugin System)

Each platform adapter is packaged as an isolated **Skill Plugin** folder containing:
- `skill.json`: manifest metadata (`id`, `name`, `version`, `platform`, `description`, `capabilities`, `author`)
- `skill.py`: Python module defining `class Skill(BaseWarmupSkill)`

## Discovery Roots
1. Built-in skills: `publisher-engine/warmup/skills/<skill_name>/`
2. Custom drop-in skills: `portable-data/publisher/warmup_skills/<skill_name>/`

Custom skills loaded from `portable-data/publisher/warmup_skills/` override built-in skills for the same `platform` or `id`, allowing operators to drop in new platform plugins without rebuilding the app.

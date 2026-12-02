"""Loader and validator for ``tier1_checklist.yaml``."""

from __future__ import annotations

from pathlib import Path

import yaml

from .models import Tier1Checklist, Tier1ChecklistItem

DEFAULT_CHECKLIST_PATH = Path(__file__).resolve().parent / "tier1_checklist.yaml"


def load_tier1_checklist(path: str | Path | None = None) -> Tier1Checklist:
    """Load and validate the Tier-1 checklist YAML using Pydantic."""
    target = Path(path) if path is not None else DEFAULT_CHECKLIST_PATH
    with target.open("r", encoding="utf-8") as f:
        data = yaml.safe_load(f)
    return Tier1Checklist.model_validate(data)


def get_checklist_items_for_track(
    track: str,
    checklist: Tier1Checklist | None = None,
) -> list[Tier1ChecklistItem]:
    """Return Tier-1 checklist items belonging to ``track``."""
    loaded = checklist if checklist is not None else load_tier1_checklist()
    return [item for item in loaded.items if item.track == track]

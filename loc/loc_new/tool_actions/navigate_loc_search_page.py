"""Tool wrapper: jump to a LOC search page using the canonical LOC adapter."""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
for candidate in (ROOT, ROOT / 'core', ROOT / 'scripts'):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))

# Reuse the registered callable. Registering twice can replace the main action.
import tools_registry as registry

navigate_loc_search_page = registry.navigate_loc_search_page

from __future__ import annotations

import re
from pathlib import Path


_FIRRTL_MODULE_RE = re.compile(
    r"^\s*(?:extmodule|module)\s+([^\s:]+).*?@\[(.*?\.scala)\s+(\d+):(\d+)\]"
)


def load_firrtl_module_map(firrtl_path: Path) -> dict[str, dict[str, object]]:
    if not firrtl_path.is_file():
        return {}
    result: dict[str, dict[str, object]] = {}
    with firrtl_path.open("r", encoding="utf-8", errors="replace") as stream:
        for raw_line in stream:
            match = _FIRRTL_MODULE_RE.search(raw_line)
            if not match:
                continue
            module, source, line, column = match.groups()
            result.setdefault(
                module,
                {
                    "mapping": "EXACT",
                    "source": source,
                    "line": int(line),
                    "column": int(column),
                    "evidence": "firrtl-source-locator",
                },
            )
    return result


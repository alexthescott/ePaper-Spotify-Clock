"""
Carries one clock's own display settings over to a new version of the file.

    merge_settings.py <old default> <this clock's file> <new default>

Prints the new default plus everything this clock had changed or added. A
setting the new version removed stays removed.
"""
import json
import sys
from typing import Any

_MISSING = object()


def merge(old: Any, mine: Any, new: Any) -> Any:
    if not isinstance(mine, dict) or not isinstance(new, dict):
        return new if mine == old else mine
    old = old if isinstance(old, dict) else {}
    merged = dict(new)
    for key, value in mine.items():
        if key in new:
            merged[key] = merge(old.get(key, _MISSING), value, new[key])
        elif key not in old:
            merged[key] = value
    return merged


if __name__ == "__main__":
    contents = []
    for path in sys.argv[1:4]:
        with open(path, encoding="utf-8") as f:
            contents.append(json.load(f))
    print(json.dumps(merge(*contents), indent=4, ensure_ascii=False))

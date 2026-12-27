"""Greps `Feature N:` comments out of the source tree into features.json.

READ THIS BEFORE TRUSTING THE OUTPUT: this script proves a *comment* exists, not that a feature
works. `features.json` feeds the dashboard's Honesty Banner, so every `implemented` claim needs a
manual pass against the code before it is shown to anyone (Implementation Plan P0-R3).

Two things were wrong with the previous version and both silently corrupted the banner:

1. `root_dir` was hardcoded to `d:\DRDO`, a path that exists on no current machine. On every other
   checkout the walk found nothing, printed an empty list, and the committed `features.json` —
   still carrying `D:\DRDO\...` paths from that machine — was never refreshed. The banner has been
   showing a frozen snapshot of a 2024 tree.
2. It only scanned `.py/.jl/.rs/.cpp/.h`, so the TypeScript dashboard was invisible to it.

Run from anywhere: `python scan_features.py [--json features.json]`.
"""

import argparse
import json
import os
import re

# Anchored to this file, not the working directory — the same rule the rest of the repo follows
# (see BUG-12 in rag.py and GetModelsDir() in the C++ core).
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

SOURCE_EXTENSIONS = (".py", ".jl", ".rs", ".cpp", ".h", ".ts", ".tsx", ".dart", ".kt", ".swift")
SKIP_DIRS = {".git", ".dart_tool", "venv", ".venv", "build", "node_modules", "__pycache__",
             "dist", "chroma_db", "opencv", "target", "models", "logs"}

FEATURE_RE = re.compile(r"Feature\s*[:\s]*(\d+)", re.IGNORECASE)
NAME_RE = re.compile(r"Feature\s*\d+\s*[:-]?\s*(.*)", re.IGNORECASE)

# The blueprint's own split. Anything at or below this id is a hardware requirement, and a comment
# mentioning it means "code that talks to the device", never "the device is present".
LAST_HARDWARE_FEATURE = 20
TOTAL_FEATURES = 135


def scan(root_dir: str = ROOT_DIR) -> dict:
    found: dict[int, dict] = {}

    for dirpath, dirnames, filenames in os.walk(root_dir):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for filename in filenames:
            if not filename.endswith(SOURCE_EXTENSIONS):
                continue
            filepath = os.path.join(dirpath, filename)
            rel_path = os.path.relpath(filepath, root_dir).replace("\\", "/")
            try:
                with open(filepath, "r", encoding="utf-8", errors="ignore") as handle:
                    for line_no, line in enumerate(handle, start=1):
                        for match in FEATURE_RE.findall(line):
                            feature_id = int(match)
                            if not 1 <= feature_id <= TOTAL_FEATURES:
                                continue  # a line number or a version string, not a feature id
                            name_match = NAME_RE.search(line)
                            name = name_match.group(1).strip() if name_match else ""
                            name = name.strip('*"/#_ ').rstrip(".")

                            entry = found.setdefault(
                                feature_id, {"id": feature_id, "name": "", "sites": []})
                            entry["sites"].append({"path": rel_path, "line": line_no,
                                                   "text": line.strip()})
                            if len(name) > len(entry["name"]):
                                entry["name"] = name
            except OSError:
                continue

    return found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--json", default=os.path.join(ROOT_DIR, "features.json"),
                        help="Where to write the machine-readable index.")
    parser.add_argument("--quiet", action="store_true", help="Write the file without printing.")
    args = parser.parse_args()

    found = scan()
    ids = sorted(found)
    hardware = [i for i in ids if i <= LAST_HARDWARE_FEATURE]
    software = [i for i in ids if i > LAST_HARDWARE_FEATURE]
    missing = [i for i in range(1, TOTAL_FEATURES + 1) if i not in found]

    payload = {
        "generated_from": "source comments only — see the module docstring; a comment is not a "
                          "working feature",
        "total_blueprint_features": TOTAL_FEATURES,
        "referenced": len(ids),
        "hardware_referenced": len(hardware),
        "software_referenced": len(software),
        "missing": missing,
        "features": [found[i] for i in ids],
    }

    with open(args.json, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, indent=2)

    if args.quiet:
        return

    print(f"Scanned: {ROOT_DIR}")
    print(f"Referenced: {len(ids)}/{TOTAL_FEATURES} "
          f"({len(hardware)} hardware, {len(software)} software)")
    print(f"Not referenced anywhere: {missing}")
    print(f"Wrote {args.json}")


if __name__ == "__main__":
    main()

from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT))

from mirror_core import MirrorError, ScrcpyRuntime


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download the scrcpy/ADB runtime that matches the current platform."
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Delete the bundled runtime and download it again.",
    )
    args = parser.parse_args()

    runtime = ScrcpyRuntime(PROJECT_ROOT)
    tools_dir = runtime.tools_dir
    tools_dir.mkdir(parents=True, exist_ok=True)

    bundled = list(tools_dir.glob(f"scrcpy*/{runtime.scrcpy_name}"))
    if bundled and not args.force:
        print(f"Bundled scrcpy already exists: {bundled[0]}")
        return 0

    if args.force and tools_dir.exists():
        print("Cleaning existing bundled runtime...")
        for child in tools_dir.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()

    print("Downloading the latest scrcpy runtime for this platform...")
    try:
        executable = runtime.install_latest()
    except MirrorError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    print(f"Prepared runtime: {executable}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

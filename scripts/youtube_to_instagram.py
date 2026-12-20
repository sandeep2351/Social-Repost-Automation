#!/usr/bin/env python3
"""Convenience wrapper for `python -m curator.youtube_to_instagram`."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from curator.youtube_to_instagram import main

if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Metadata-only CPU factory. Safe to import: no installations, keys or execution."""
from pathlib import Path
import sys

def main():
    root = Path(__file__).resolve().parents[2]
    if (root / 'curation').is_dir():
        sys.path.insert(0, str(root))
    from curation.cloud.factory import main as factory
    factory()

if __name__ == '__main__':
    main()

#!/usr/bin/env python3
"""Import existing bounds without inventing new audit evidence or downloading media."""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from curation.cloud.commands import import_main

if __name__ == '__main__':
    import_main()

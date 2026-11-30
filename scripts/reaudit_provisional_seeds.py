#!/usr/bin/env python3
"""Metadata-only public YouTube cloud factory entrypoint. No import side effects."""
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from curation.cloud.commands import reaudit_main as main

if __name__ == '__main__':
    main()

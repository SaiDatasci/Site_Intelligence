#!/usr/bin/env python3
"""
Hakase Site Intelligence — standalone service entry point.

    python main.py config                       # effective configuration
    python main.py db init                      # create / migrate the database
    python main.py mesh build                   # index data/terminology/source/desc2026.xml (+ supp2026)
    python main.py mesh match "Ovarian cancer"  # try the matcher
    python main.py ingest updates --cond "Alzheimer" --since 2021-01-01
    python main.py sites review --country ES
    python main.py report sites --mesh D000544 --country ES

See README.md for the full workflow.
"""
from __future__ import annotations

from site_intelligence.cli import main

if __name__ == "__main__":
    raise SystemExit(main())

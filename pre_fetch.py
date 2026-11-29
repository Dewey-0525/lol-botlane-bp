#!/usr/bin/env python3
"""Build an isolated, fully scoped KR candidate. Publication belongs to update_data.py.

The former mega/flat-matrix collector is no longer a production entry point.
"""
from scripts.collect_kr_snapshot import main


if __name__ == '__main__':
    raise SystemExit(main())

#!/usr/bin/env bash
# Superseded by tools/check.py (v1.1.0), which contains every check this script had plus the installer scenarios.
# Kept so old instructions still work:  bash dev/seed-check.sh  ==  python3 tools/check.py
exec python3 "$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/tools/check.py" "$@"

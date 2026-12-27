#!/usr/bin/env bash
# Startet die komplette SAL Suite
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/sal-suite.sh" start "$@"

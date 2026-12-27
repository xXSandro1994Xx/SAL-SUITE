#!/usr/bin/env bash
# Stoppt die komplette SAL Suite sauber (alle Daten bleiben erhalten)
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/sal-suite.sh" stop "$@"

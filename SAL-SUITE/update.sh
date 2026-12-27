#!/usr/bin/env bash
# Aktualisiert die SAL Suite (Git Pull + Rebuild + Restart ohne Datenverlust)
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/sal-suite.sh" update "$@"

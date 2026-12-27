#!/usr/bin/env bash
# Zeigt Status, IP-Adresse, NetBIOS-Name (SAL-SUITE) und alle URLs an
exec "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/sal-suite.sh" status "$@"

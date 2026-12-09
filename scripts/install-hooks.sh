#!/usr/bin/env bash
# Einmal nach dem Klonen ausfuehren: aktiviert den Secret-Scanner als Pre-Commit-Hook.
set -euo pipefail
git config core.hooksPath .githooks
echo "Pre-Commit-Hook aktiv (gitleaks)."

#!/bin/sh
# Intended for the reviewed local QA service only. No retry or production fallback.
set -eu
[ "$(id -un)" = medeveloper ] || { printf '%s\n' 'QA launcher must run as medeveloper' >&2; exit 1; }
cd /opt/magical-engine
: "${ME_QA_DATA_DIR:?Set the dedicated QA data directory}"
: "${ME_QA_REVISION:?Set the reviewed full commit SHA}"
exec /opt/magical-engine/.venv/bin/python -m magical_engine.qa_launcher

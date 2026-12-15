#!/bin/sh
set -eu
docker compose --profile test config --quiet
docker compose up --build --wait --wait-timeout 180
python3 scripts/smoke.py
docker compose --profile test run --build --rm tests

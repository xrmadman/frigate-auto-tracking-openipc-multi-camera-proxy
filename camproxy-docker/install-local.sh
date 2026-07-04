#!/bin/sh
set -eu

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from .env.example"
fi

mkdir -p data
if [ ! -f data/cameras.yaml ]; then
  cp data/cameras.yaml.example data/cameras.yaml
  echo "Created data/cameras.yaml from data/cameras.yaml.example"
fi

echo "Edit .env and data/cameras.yaml if needed, then start with:"
echo "  docker compose up -d --build"

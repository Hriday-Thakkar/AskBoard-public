#!/usr/bin/env bash
# Pull the Ollama generation models the RAG pipeline and eval/configs.json use.
#
# The backend never pulls a model itself: /rag/compare returns 400 for a model
# that is not pulled, and auto-answer marks the question FAILED. Run this once
# on every machine that serves the app (your laptop and the deployed VM).
#
# Usage:
#   scripts/pull_models.sh                      # the default set below
#   scripts/pull_models.sh qwen2.5:3b ...       # specific tags
#   COMPOSE_FILE=docker-compose.prod.yml scripts/pull_models.sh   # on the VM
set -euo pipefail

DEFAULT_MODELS=(
  "qwen2.5:1.5b"  # baseline generator (instructions.md T6)
  "qwen2.5:3b"    # generation-model comparison: same family, larger
  "llama3.2:1b"   # generation-model comparison: similar size, other family
)

if [ "$#" -gt 0 ]; then
  models=("$@")
else
  models=("${DEFAULT_MODELS[@]}")
fi

for model in "${models[@]}"; do
  echo "Pulling ${model} ..."
  docker compose exec -T ollama ollama pull "${model}"
done

echo "Models now available:"
docker compose exec -T ollama ollama list

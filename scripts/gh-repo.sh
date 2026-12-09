#!/usr/bin/env bash
# Wrapper for `gh` CLI that strictly uses the repository-scoped GH_TOKEN from .env.github
# and isolates GH_CONFIG_DIR so it NEVER falls back to global ~/.config/gh credentials.
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ENV_FILE="${REPO_ROOT}/.env.github"

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "Error: ${ENV_FILE} not found. Add GH_TOKEN=<repo-scoped-pat> to .env.github." >&2
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a

if [[ -z "${GH_TOKEN:-}" ]]; then
  echo "Error: GH_TOKEN is empty in ${ENV_FILE}." >&2
  exit 1
fi

ISOLATED_GH_DIR="$(mktemp -d)"
trap 'rm -rf "${ISOLATED_GH_DIR}"' EXIT

export GH_CONFIG_DIR="${ISOLATED_GH_DIR}"
export GH_TOKEN
gh "$@"

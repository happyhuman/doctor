#!/usr/bin/env bash
#
# Run Doctor over one or more markdown pages.
#
#   ./doctor.sh --docs DIR --src DIR [options] PAGE [PAGE...]
#
# Writes to the output directory:
#   findings.csv   every claim, one row — the raw record
#   report.html    generated from that csv, for a human to read
#   summary.json   counts and timing
#
# The CSV is the source of truth. The HTML is a view of it, so you can
# regenerate the report at any time:
#   python -m doctor.csv_report out/findings.csv -o out/report.html
#
set -euo pipefail

DOCS=""; SRC=""; TESTS=""; OUT="doctor-out"; MAP=""; PAGES=()
AGENT=0; MODEL=""; MAX_LINES=400; CONCURRENCY=8

usage() {
  sed -n '2,17p' "$0" | sed 's/^# \{0,1\}//'
  cat <<'EOF'

Required:
  --docs DIR         root of the documentation (pages are given relative to it)
  --src DIR          root of the source to check against

Optional:
  --map FILE         prebuilt code map; built from --src if omitted
  --tests DIR        test root, used as evidence by the agent
  -o, --out DIR      output directory (default: doctor-out)
  --agent            also run the ADK agent (needs credentials, see below)
  --model NAME       model for the agent (default: gemini-3.7-flash)
  --max-lines N      lines of each page to read (default: 400)
  --concurrency N    pages in flight at once (default: 8)
  --all              check every .md under --docs
  -h, --help

For --agent:
  export GOOGLE_GENAI_USE_VERTEXAI=1
  export GOOGLE_CLOUD_PROJECT=your-project
  export GOOGLE_CLOUD_LOCATION=global

Examples:
  ./doctor.sh --docs ../adk-docs --src ../adk-python/src/google/adk \
      docs/agents/llm-agents.md docs/runtime/runconfig.md

  ./doctor.sh --docs ../adk-docs --src ../adk-python/src/google/adk \
      --all -o nightly

  ./doctor.sh --docs ../adk-docs --src ../adk-python/src/google/adk \
      --tests ../adk-python/tests --agent docs/agents/llm-agents.md
EOF
}

ALL=0
while [[ $# -gt 0 ]]; do
  case "$1" in
    --docs)        DOCS="$2"; shift 2 ;;
    --src)         SRC="$2"; shift 2 ;;
    --tests)       TESTS="$2"; shift 2 ;;
    --map)         MAP="$2"; shift 2 ;;
    -o|--out)      OUT="$2"; shift 2 ;;
    --model)       MODEL="$2"; shift 2 ;;
    --max-lines)   MAX_LINES="$2"; shift 2 ;;
    --concurrency) CONCURRENCY="$2"; shift 2 ;;
    --agent)       AGENT=1; shift ;;
    --all)         ALL=1; shift ;;
    -h|--help)     usage; exit 0 ;;
    -*)            echo "unknown option: $1" >&2; usage; exit 2 ;;
    *)             PAGES+=("$1"); shift ;;
  esac
done

[[ -z "$DOCS" ]] && { echo "error: --docs is required" >&2; usage; exit 2; }
[[ -z "$SRC"  ]] && { echo "error: --src is required"  >&2; usage; exit 2; }
[[ -d "$DOCS" ]] || { echo "error: --docs '$DOCS' is not a directory" >&2; exit 2; }
[[ -d "$SRC"  ]] || { echo "error: --src '$SRC' is not a directory"  >&2; exit 2; }

PY="python3"
[[ -x "./.venv/bin/python" ]] && PY="./.venv/bin/python"

if (( ALL )); then
  while IFS= read -r f; do PAGES+=("$f"); done \
    < <(cd "$DOCS" && find . -name '*.md' | sed 's|^\./||' | sort)
fi
(( ${#PAGES[@]} )) || { echo "error: no pages given (or use --all)" >&2; exit 2; }

mkdir -p "$OUT"

# Build the code map unless one was supplied. Parsing, never importing — so it
# works on any checkout with no install step.
if [[ -z "$MAP" ]]; then
  MAP="$OUT/code_map.json"
  echo "==> indexing $SRC"
  "$PY" -m doctor.cli index "$SRC" -o "$MAP"
fi

echo "==> checking ${#PAGES[@]} page(s)"
ARGS=(-m doctor.batch "${PAGES[@]}" --docs "$DOCS" --map "$MAP" -o "$OUT"
      --src "$SRC" --max-lines "$MAX_LINES" --concurrency "$CONCURRENCY")
[[ -n "$TESTS" ]] && ARGS+=(--tests "$TESTS")
[[ -n "$MODEL" ]] && ARGS+=(--model "$MODEL")
(( AGENT )) && ARGS+=(--agent)

"$PY" "${ARGS[@]}"

#!/bin/sh
set -eu
root=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
export PYTHONDONTWRITEBYTECODE=1
case "${1:-}" in
  build)
    shift
    for arg do
      case "$arg" in
        --config|--config=*) exec python3 -B "$root/src/app.py" build "$@" ;;
      esac
    done
    exec python3 -B "$root/src/app.py" build --config "$root/src/config.terra.json" "$@" ;;
  demo) shift; unset OPENAI_API_KEY OPENAI_BASE_URL; exec python3 -B "$root/src/app.py" serve --recorded --run "$root/demo/result" --artifacts "$root/build" --input "$root/demo/inputs/tasks.jsonl" "$@" ;;
  ledger) shift; exec python3 -B "$root/tools/release_ledger.py" "$@" ;;
  verify) shift; exec python3 -B "$root/tools/verify.py" "$@" ;;
  release-demo) shift; exec python3 -B "$root/tools/release_demo.py" "$@" ;;
  iterate) shift; exec python3 -B "$root/src/iteration.py" "$@" ;;
  evaluate) shift; exec python3 -B "$root/src/evaluation_plugins.py" "$@" ;;
  registry|release|compare|gate)
    command=$1; shift
    case "$command" in
      registry) module=registry.py ;;
      release) module=releases.py ;;
      compare) module=compare_runs.py ;;
      gate) module=evaluate_gate.py ;;
    esac
    exec python3 -B "$root/src/$module" "$@" ;;
  *) exec python3 -B "$root/src/app.py" "$@" ;;
esac

#!/bin/zsh
# Fresh-machine test: clean pipx home, a clean source export, DuckDB, no Docker.
# Ollama on localhost:11434 is the one shared service.
set -u
F=${1:?usage: fresh_machine_test.sh <work-folder>}; WT=$(git rev-parse --show-toplevel)
case "$F" in /|"$HOME"|"") echo "refusing to wipe $F"; exit 2;; esac
rm -rf $F; mkdir -p $F/tree $F/work
unset $(env | grep -o '^CORPUS_KB_[A-Z_]*') PYTHONPATH 2>/dev/null
step() { echo "\n### $1"; }
step "export a clean tree (git archive HEAD)"; git -C $WT archive HEAD | tar -x -C $F/tree; echo ok
export PIPX_HOME=$F/pipx PIPX_BIN_DIR=$F/bin
step "pipx install corpus-kb[duckdb]"; t=$(date +%s)
uvx pipx install --python python3.11 "$F/tree[duckdb]" 2>&1 | tail -5; echo "rc=$? seconds=$(( $(date +%s)-t ))"
cd $F/work
step "corpus-kb --version"; $F/bin/corpus-kb --version; echo rc=$?
step "corpus-kb quickstart --backend duckdb"; $F/bin/corpus-kb quickstart --backend duckdb 2>&1 | tail -40; echo rc=$?
step "config.yaml written"; cat config.yaml
step "corpus-kb demo-kb"; t=$(date +%s); $F/bin/corpus-kb demo-kb 2>&1 | tail -25; echo "rc=$? seconds=$(( $(date +%s)-t ))"
step "corpus-kb search"; $F/bin/corpus-kb search "How do I run a hybrid search?" 2>&1 | head -30; echo rc=$?
step "corpus-kb ask"; $F/bin/corpus-kb ask "What storage engines does Corpus-KB support?" 2>&1 | head -30; echo rc=$?
step "corpus-kb search-graph + graph-neighbors"; $F/bin/corpus-kb search-graph "Corpus" 2>&1 | head -20; echo rc=$?
step "corpus-kb doctor"; $F/bin/corpus-kb doctor 2>&1 | tail -40; echo rc=$?
step "files"; ls -la $F/work

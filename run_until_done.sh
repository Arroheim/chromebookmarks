#!/usr/bin/env bash
# Перезапускает шаг sort.py, пока он не завершится полностью —
# на случай обрыва соединения с LLM-провайдером (локальным или облачным)
# посреди прогона, или kill фонового процесса.
# Опирается на встроенный в sort.py resume (пишет прогресс на диск после каждого батча).
set -euo pipefail
IFS=$'\n\t'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CLASSIFIED_FILE="${SCRIPT_DIR}/run/classified.json"
LIVE_BOOKMARKS_FILE="${HOME}/Library/Application Support/Google/Chrome/Default/Bookmarks"
MAX_ATTEMPTS=50

usage() {
    echo "Использование: $(basename "$0") --classify|--subtaxonomy|--subclassify [доп. флаги sort.py, напр. --provider openrouter --model deepseek/deepseek-chat]" >&2
}

is_done() {
    local mode="$1"
    case "$mode" in
        --classify)
            python3 -c "
import json, sys

def flatten(node):
    urls = []
    if node.get('type') == 'url':
        urls.append(node.get('url', ''))
    for c in node.get('children', []):
        urls.extend(flatten(c))
    return urls

with open('${LIVE_BOOKMARKS_FILE}') as f:
    raw = json.load(f)
original = set()
for root in raw['roots'].values():
    original.update(flatten(root))

with open('${CLASSIFIED_FILE}') as f:
    classified = json.load(f)

missing = original - set(classified.keys())
if missing:
    print(f'  осталось необработанных URL: {len(missing)}')
sys.exit(0 if not missing else 1)
"
            ;;
        --subclassify)
            python3 -c "
import json, sys
with open('${CLASSIFIED_FILE}') as f:
    classified = json.load(f)
remaining = sum(1 for v in classified.values() if 'subcategory' not in v)
if remaining:
    print(f'  осталось без подкатегории: {remaining}')
sys.exit(0 if remaining == 0 else 1)
"
            ;;
        --subtaxonomy)
            python3 -c "
import json, sys
from collections import Counter

SUBSPLIT_THRESHOLD = 50

with open('${CLASSIFIED_FILE}') as f:
    classified = json.load(f)
counts = Counter(v['category'] for v in classified.values())

subtax_path = '${SCRIPT_DIR}/run/subtaxonomy.json'
try:
    with open(subtax_path) as f:
        subtaxonomy = json.load(f)
except FileNotFoundError:
    subtaxonomy = {}

to_split = [cat for cat, n in counts.items() if n >= SUBSPLIT_THRESHOLD]
missing = [cat for cat in to_split if cat not in subtaxonomy]
if missing:
    print(f'  осталось категорий без подкатегорий: {len(missing)} ({\", \".join(missing)})')
sys.exit(0 if not missing else 1)
"
            ;;
        *)
            usage
            exit 1
            ;;
    esac
}

main() {
    local mode="${1:-}"
    if [[ -z "$mode" ]]; then
        usage
        exit 1
    fi
    shift
    local extra_args=("$@")
    mkdir -p "${SCRIPT_DIR}/run"
    local log_file="${SCRIPT_DIR}/run/${mode#--}.log"

    for attempt in $(seq 1 "$MAX_ATTEMPTS"); do
        echo "=== ${mode}: попытка ${attempt}/${MAX_ATTEMPTS} ===" | tee -a "$log_file"
        uv run "${SCRIPT_DIR}/sort.py" "$mode" "${extra_args[@]}" 2>&1 | tee -a "$log_file" || true

        if is_done "$mode"; then
            echo "${mode}: завершено." | tee -a "$log_file"
            exit 0
        fi

        echo "${mode}: не завершено, перезапуск через 5с..." | tee -a "$log_file"
        sleep 5
    done

    echo "${mode}: достигнут лимит попыток (${MAX_ATTEMPTS})." | tee -a "$log_file"
    exit 1
}

main "$@"

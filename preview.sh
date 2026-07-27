#!/usr/bin/env bash
# Запускает отдельный Chrome с закладками из run/Bookmarks для предпросмотра.
# Основной профиль Chrome не затрагивается.
set -euo pipefail
IFS=$'\n\t'

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BOOKMARKS_FILE="${SCRIPT_DIR}/run/Bookmarks"
PROFILE_DIR="${SCRIPT_DIR}/run/preview-profile"

usage() {
    cat <<EOF
Использование: $(basename "$0") [опции]

Предпросмотр отсортированных закладок в отдельном профиле Chrome.

Опции:
  -f, --file PATH   файл Bookmarks для предпросмотра (по умолчанию: run/Bookmarks)
  --fresh           пересоздать профиль с нуля (сбросить состояние Chrome)
  -h, --help        показать эту справку
EOF
}

main() {
    local fresh=0

    while [[ $# -gt 0 ]]; do
        case "$1" in
            -f|--file)
                BOOKMARKS_FILE="$2"
                shift 2
                ;;
            --fresh)
                fresh=1
                shift
                ;;
            -h|--help)
                usage
                exit 0
                ;;
            *)
                echo "Неизвестная опция: $1" >&2
                usage >&2
                exit 1
                ;;
        esac
    done

    if [[ ! -f "$BOOKMARKS_FILE" ]]; then
        echo "Ошибка: файл не найден: $BOOKMARKS_FILE" >&2
        echo "Сначала собери его: uv run sort.py --build" >&2
        exit 1
    fi

    if [[ "$fresh" -eq 1 && -d "$PROFILE_DIR" ]]; then
        echo "Пересоздаю профиль..."
        rm -rf "$PROFILE_DIR"
    fi

    mkdir -p "${PROFILE_DIR}/Default"
    cp "$BOOKMARKS_FILE" "${PROFILE_DIR}/Default/Bookmarks"

    echo "Закладки: $BOOKMARKS_FILE"
    echo "Профиль:  $PROFILE_DIR"
    echo "Запускаю Chrome (панель закладок: Cmd+Shift+B)..."

    open -na "Google Chrome" --args \
        --user-data-dir="$PROFILE_DIR" \
        --no-first-run \
        --no-default-browser-check
}

main "$@"

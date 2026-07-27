#!/usr/bin/env python3
# /// script
# requires-python = ">=3.11"
# dependencies = ["openai"]
# ///

import json
import os
import re
import random
import argparse
import shutil
import subprocess
import time
import uuid
from pathlib import Path
from collections import defaultdict, Counter
from itertools import count
from urllib.parse import urlparse
from openai import OpenAI

BOOKMARKS_PATH = Path.home() / "Library/Application Support/Google/Chrome/Default/Bookmarks"
RUN_DIR = Path("run")
TAXONOMY_FILE = RUN_DIR / "taxonomy.json"
SUBTAXONOMY_FILE = RUN_DIR / "subtaxonomy.json"
CLASSIFIED_FILE = RUN_DIR / "classified.json"
OUTPUT_FILE = RUN_DIR / "Bookmarks"
BACKUP_FILE = RUN_DIR / "Bookmarks.backup"
USAGE_FILE = RUN_DIR / "usage.json"

# Любой локальный сервер с OpenAI-совместимым /v1 API — LM Studio, Ollama,
# llama.cpp server, vLLM и т.п. Переопределяется через LOCAL_API_URL в .env,
# т.к. адрес зависит от конкретной машины пользователя.
LOCAL_API_URL = "http://localhost:1234/v1"
OPENROUTER_URL = "https://openrouter.ai/api/v1"
SAMPLE_SIZE = 300
BATCH_SIZE = 50
SUBSPLIT_THRESHOLD = 50  # категории с меньшим числом закладок не дробим
SUBCAT_FALLBACK = "Остальное"

# $ за 1M токенов (вход, выход) — для оценки стоимости платных провайдеров
PRICING = {
    "deepseek/deepseek-v4-pro": (0.435, 0.87),
}

# Задаются в main() по CLI-флагам --provider / --model
PROVIDER = "local"
MODEL_OVERRIDE = None

# Накопленный расход токенов за этот процесс (сбрасывается при перезапуске —
# для реального суммарного расхода см. USAGE_FILE, который переживает kill/resume)
TOKEN_USAGE = {"prompt": 0, "completion": 0}


def atomic_write(path, text):
    """Пишет во временный файл и переименовывает — иначе kill процесса ровно
    посреди write_text() оставляет обрезанный/невалидный JSON, и resume при
    следующем запуске падает на json.loads() вместо того чтобы продолжить."""
    tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _load_persisted_usage():
    if not USAGE_FILE.exists():
        return {}
    return json.loads(USAGE_FILE.read_text(encoding="utf-8"))


def _cost_for(model, prompt, completion):
    pricing = PRICING.get(model)
    if not pricing:
        return None
    in_price, out_price = pricing
    return prompt / 1_000_000 * in_price + completion / 1_000_000 * out_price


def track_usage(response):
    usage = getattr(response, "usage", None)
    if usage is None:
        return
    prompt = usage.prompt_tokens or 0
    completion = usage.completion_tokens or 0
    TOKEN_USAGE["prompt"] += prompt
    TOKEN_USAGE["completion"] += completion

    # Пишем на диск после каждого вызова API, а не только в конце команды —
    # иначе расход, потраченный в прогоне, который потом убьют/оборвут,
    # исчезает из статистики, хотя провайдер его всё равно списал.
    if PROVIDER == "openrouter":
        key = MODEL_OVERRIDE or "unknown"
        persisted = _load_persisted_usage()
        entry = persisted.setdefault(key, {"prompt": 0, "completion": 0})
        entry["prompt"] += prompt
        entry["completion"] += completion
        RUN_DIR.mkdir(exist_ok=True)
        atomic_write(USAGE_FILE, json.dumps(persisted, ensure_ascii=False, indent=2))


def print_usage_summary():
    prompt, completion = TOKEN_USAGE["prompt"], TOKEN_USAGE["completion"]
    if prompt == 0 and completion == 0:
        return
    print(f"\nТокены за этот запуск: {prompt:,} вход / {completion:,} выход / {prompt + completion:,} всего")
    cost = _cost_for(MODEL_OVERRIDE, prompt, completion)
    if cost is not None:
        print(f"Оценка стоимости за этот запуск ({MODEL_OVERRIDE}): ${cost:.4f}")

    if PROVIDER == "openrouter":
        persisted = _load_persisted_usage().get(MODEL_OVERRIDE or "unknown")
        if persisted:
            total_prompt, total_completion = persisted["prompt"], persisted["completion"]
            total_cost = _cost_for(MODEL_OVERRIDE, total_prompt, total_completion)
            print(
                f"Накоплено за все запуски (включая прерванные) для {MODEL_OVERRIDE}: "
                f"{total_prompt + total_completion:,} токенов"
                + (f", ~${total_cost:.4f}" if total_cost is not None else "")
            )
            print("Ориентируйся на панель OpenRouter (Usage по ключу) как на источник истины — оценка здесь приблизительная.")


def load_dotenv():
    env_path = Path(__file__).parent / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


def get_client():
    if PROVIDER == "openrouter":
        api_key = os.environ.get("OPENROUTER_API_KEY")
        if not api_key:
            raise RuntimeError("OPENROUTER_API_KEY не найден в .env или окружении")
        return OpenAI(base_url=OPENROUTER_URL, api_key=api_key)
    local_url = os.environ.get("LOCAL_API_URL", LOCAL_API_URL)
    return OpenAI(base_url=local_url, api_key="not-needed")


def get_model_name(client):
    if PROVIDER == "openrouter":
        if not MODEL_OVERRIDE:
            raise RuntimeError("Для --provider openrouter обязателен --model (например: deepseek/deepseek-chat)")
        return MODEL_OVERRIDE
    if MODEL_OVERRIDE:
        return MODEL_OVERRIDE
    try:
        models = client.models.list()
        if models.data:
            return models.data[0].id
    except Exception as e:
        raise RuntimeError(f"Не удалось подключиться к локальному серверу ({client.base_url}): {e}")
    raise RuntimeError("Локальный сервер не вернул ни одной модели — укажи --model явно")


def strip_thinking(text):
    return re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()


def extract_json_list(text):
    text = strip_thinking(text)
    start = text.find("[")
    if start == -1:
        raise ValueError(f"JSON-массив не найден в ответе:\n{text[:300]}")
    depth = 0
    for i, ch in enumerate(text[start:], start):
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                return json.loads(text[start : i + 1])
    raise ValueError(f"Незакрытый JSON-массив в ответе:\n{text[:300]}")


# ─── Парсинг закладок ────────────────────────────────────────────────────────

def load_bookmarks_raw():
    with open(BOOKMARKS_PATH, encoding="utf-8") as f:
        return json.load(f)


def flatten_bookmarks(node):
    results = []
    if node.get("type") == "url":
        results.append(
            {
                "title": node.get("name", "").strip(),
                "url": node.get("url", ""),
                "date_added": node.get("date_added", "0"),
                "guid": node.get("guid", ""),
            }
        )
    for child in node.get("children", []):
        results.extend(flatten_bookmarks(child))
    return results


def deduplicate(bookmarks):
    seen = {}
    for bm in bookmarks:
        if bm["url"] not in seen:
            seen[bm["url"]] = bm
    return list(seen.values())


def load_and_prepare():
    raw = load_bookmarks_raw()
    all_bm = []
    for root_node in raw["roots"].values():
        all_bm.extend(flatten_bookmarks(root_node))

    before = len(all_bm)
    unique = deduplicate(all_bm)
    after = len(unique)

    print(f"  Загружено:          {before}")
    print(f"  После дедупликации: {after}  (удалено {before - after} дублей)")
    return unique


# ─── --stats ─────────────────────────────────────────────────────────────────

def cmd_stats():
    print("\n=== Статистика закладок ===\n")
    raw = load_bookmarks_raw()
    all_bm = []
    for root_node in raw["roots"].values():
        all_bm.extend(flatten_bookmarks(root_node))

    unique = deduplicate(all_bm)

    domains = Counter()
    for bm in unique:
        try:
            netloc = urlparse(bm["url"]).netloc
            domain = re.sub(r"^www\.", "", netloc)
            if domain:
                domains[domain] += 1
        except Exception:
            pass

    print(f"  Всего закладок:  {len(all_bm)}")
    print(f"  Уникальных:      {len(unique)}")
    print(f"  Дублей:          {len(all_bm) - len(unique)}")
    print(f"\n  Топ-20 доменов:")
    for domain, cnt in domains.most_common(20):
        bar = "█" * min(cnt // 5, 30)
        print(f"    {cnt:4d}  {domain:<45} {bar}")
    print()


# ─── --taxonomy ───────────────────────────────────────────────────────────────

def cmd_taxonomy():
    RUN_DIR.mkdir(exist_ok=True)

    client = get_client()
    model = get_model_name(client)
    print(f"Модель: {model}\n")

    print("Загружаю закладки...")
    bookmarks = load_and_prepare()

    if not BACKUP_FILE.exists():
        shutil.copy2(BOOKMARKS_PATH, BACKUP_FILE)
        print(f"Бэкап сохранён: {BACKUP_FILE}")

    sample = random.sample(bookmarks, min(SAMPLE_SIZE, len(bookmarks)))
    sample_text = "\n".join(
        f"- {bm['title']} | {bm['url']}" for bm in sample
    )

    print(f"\nГенерирую таксономию на основе {len(sample)} закладок...")

    prompt = f"""Ты помогаешь организовать закладки браузера. Вот примеры закладок пользователя:

{sample_text}

Задача: создай список из 15–25 категорий для организации ВСЕХ этих закладок.
Требования:
- Категории конкретные, но не слишком узкие
- Формат "Раздел / Подраздел" допустим (не больше 2 уровней)
- Все названия на русском языке
- Обязательно включи "Разное" для всего остального

Верни ТОЛЬКО JSON-массив строк, без пояснений.
Пример: ["Программирование / Python", "DevOps", "AI и ML", "Видео", "Покупки", "Разное"]"""

    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": "/no_think Отвечай только JSON, без размышлений."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.3,
    )
    track_usage(response)

    taxonomy = extract_json_list(response.choices[0].message.content)

    if not any("Разное" in cat for cat in taxonomy):
        taxonomy.append("Разное")

    atomic_write(TAXONOMY_FILE, json.dumps(taxonomy, ensure_ascii=False, indent=2))

    print(f"\nСгенерировано {len(taxonomy)} категорий:\n")
    for cat in taxonomy:
        print(f"  • {cat}")
    print(f"\nСохранено: {TAXONOMY_FILE}")
    print("Отредактируй при необходимости, затем запусти --classify")
    print_usage_summary()


# ─── --classify ───────────────────────────────────────────────────────────────

def do_classify_batch(client, model, batch, taxonomy, fallback="Разное", context=""):
    categories_str = "\n".join(f"- {cat}" for cat in taxonomy)
    bookmarks_str = "\n".join(
        f"{i + 1}. {bm['title']} | {bm['url']}" for i, bm in enumerate(batch)
    )

    prompt = f"""{context}Доступные категории:
{categories_str}

Закладки:
{bookmarks_str}

Для каждой закладки выбери одну категорию из списка выше.
Если ни одна не подходит — используй "{fallback}".

Верни ТОЛЬКО JSON-массив, без пояснений:
[{{"id": 1, "category": "название"}}, ...]"""

    response = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": "/no_think Отвечай только JSON."},
            {"role": "user", "content": prompt},
        ],
        temperature=0.1,
    )
    track_usage(response)

    return extract_json_list(response.choices[0].message.content)


def build_result_map(results):
    result_map = {}
    for r in results:
        if not isinstance(r, dict):
            continue
        try:
            rid = int(r["id"])
        except (KeyError, TypeError, ValueError):
            continue
        result_map[rid] = r.get("category")
    return result_map


def resolve_category(category, taxonomy, default="Разное"):
    if not isinstance(category, str) or not category.strip():
        return default
    if category in taxonomy:
        return category
    lower = category.lower()
    for t in taxonomy:
        if t.lower() == lower:
            return t

    # Нечёткое совпадение по подстроке — только когда кандидат единственный.
    # Если совпадений несколько (например, ответ модели "Игры" пересекается
    # и с "Современные игры", и с "Ретро игры"), выбор первого по порядку в
    # taxonomy был бы произвольным и никак не залогированным — лучше явно
    # уйти в fallback и оставить след в консоли, чем угадывать.
    candidates = [t for t in taxonomy if lower in t.lower() or t.lower() in lower]
    if len(candidates) == 1:
        print(f"\n  ⚠ нечёткое совпадение категории: {category!r} → {candidates[0]!r}", end="")
        return candidates[0]
    if len(candidates) > 1:
        print(f"\n  ⚠ неоднозначная категория {category!r} (кандидаты: {candidates}) → {default!r}", end="")
    return default


def print_distribution(classified):
    dist = Counter(v["category"] for v in classified.values())
    print("\nРаспределение по категориям:")
    for cat, cnt in sorted(dist.items(), key=lambda x: -x[1]):
        bar = "█" * min(cnt // 10, 25)
        print(f"  {cnt:4d}  {cat:<45} {bar}")


def cmd_classify():
    if not TAXONOMY_FILE.exists():
        print("Ошибка: taxonomy.json не найден. Сначала запусти --taxonomy")
        return

    taxonomy = json.loads(TAXONOMY_FILE.read_text(encoding="utf-8"))
    print(f"Категорий: {len(taxonomy)}\n")

    client = get_client()
    model = get_model_name(client)
    print(f"Модель: {model}\n")

    print("Загружаю закладки...")
    bookmarks = load_and_prepare()

    classified = {}
    if CLASSIFIED_FILE.exists():
        classified = json.loads(CLASSIFIED_FILE.read_text(encoding="utf-8"))
        print(f"Resume: уже обработано {len(classified)} закладок")

    remaining = [bm for bm in bookmarks if bm["url"] not in classified]
    total = len(bookmarks)

    if not remaining:
        print("Все закладки уже классифицированы!")
        print_distribution(classified)
        return

    print(f"Осталось: {len(remaining)} из {total}\n")

    batches = [remaining[i : i + BATCH_SIZE] for i in range(0, len(remaining), BATCH_SIZE)]
    done = total - len(remaining)

    for batch_num, batch in enumerate(batches, 1):
        pct = done / total * 100
        print(f"[{pct:5.1f}%] Батч {batch_num}/{len(batches)}...", end=" ", flush=True)

        try:
            results = do_classify_batch(client, model, batch, taxonomy)
            result_map = build_result_map(results)

            missing = len(batch) - sum(1 for i in range(1, len(batch) + 1) if i in result_map)
            if missing > len(batch) // 2:
                print(f"ВНИМАНИЕ: модель вернула ответы только для {len(batch) - missing} из {len(batch)}")

            for i, bm in enumerate(batch, 1):
                category = resolve_category(result_map.get(i), taxonomy)
                classified[bm["url"]] = {
                    "title": bm["title"],
                    "url": bm["url"],
                    "date_added": bm["date_added"],
                    "category": category,
                }

            done += len(batch)
            print(f"OK  (+{len(batch)})")

        except Exception as e:
            print(f"ОШИБКА: {e}")
            print("Прогресс сохранён. Повтори --classify для продолжения.")
            atomic_write(CLASSIFIED_FILE, json.dumps(classified, ensure_ascii=False, indent=2))
            return

        atomic_write(CLASSIFIED_FILE, json.dumps(classified, ensure_ascii=False, indent=2))
        time.sleep(0.3)

    print(f"\nГотово! Классифицировано {len(classified)} закладок.")
    print_distribution(classified)
    print_usage_summary()


# ─── --subtaxonomy ────────────────────────────────────────────────────────────

def cmd_subtaxonomy():
    if not CLASSIFIED_FILE.exists():
        print("Ошибка: classified.json не найден. Сначала запусти --classify")
        return

    classified = json.loads(CLASSIFIED_FILE.read_text(encoding="utf-8"))
    groups = defaultdict(list)
    for bm in classified.values():
        groups[bm["category"]].append(bm)

    subtaxonomy = {}
    if SUBTAXONOMY_FILE.exists():
        subtaxonomy = json.loads(SUBTAXONOMY_FILE.read_text(encoding="utf-8"))
        print(f"Resume: подкатегории уже есть для {len(subtaxonomy)} категорий")

    to_split = {
        cat: bms
        for cat, bms in groups.items()
        if len(bms) >= SUBSPLIT_THRESHOLD and cat not in subtaxonomy
    }
    skipped = [cat for cat, bms in groups.items() if len(bms) < SUBSPLIT_THRESHOLD]

    if skipped:
        print(f"Не дробим (меньше {SUBSPLIT_THRESHOLD}): {', '.join(skipped)}")
    if not to_split:
        print("Все крупные категории уже обработаны.")
        return

    client = get_client()
    model = get_model_name(client)
    print(f"Модель: {model}")
    print(f"Дробим {len(to_split)} категорий\n")

    for cat, bms in sorted(to_split.items(), key=lambda x: -len(x[1])):
        print(f"  [{cat}] ({len(bms)} закладок)...", end=" ", flush=True)

        sample = random.sample(bms, min(150, len(bms)))
        sample_text = "\n".join(f"- {bm['title']} | {bm['url']}" for bm in sample)

        prompt = f"""Все закладки ниже относятся к категории «{cat}». Примеры:

{sample_text}

Задача: предложи 4–8 подкатегорий, чтобы разбить категорию «{cat}» на понятные группы.
Требования:
- Названия короткие, на русском
- Без повторения названия родительской категории
- Обязательно включи "{SUBCAT_FALLBACK}" для всего, что не влезло

Верни ТОЛЬКО JSON-массив строк, без пояснений."""

        try:
            response = client.chat.completions.create(
                model=model,
                messages=[
                    {"role": "system", "content": "/no_think Отвечай только JSON."},
                    {"role": "user", "content": prompt},
                ],
                temperature=0.3,
            )
            track_usage(response)
            subcats = extract_json_list(response.choices[0].message.content)
            subcats = [s for s in subcats if isinstance(s, str) and s.strip()]
            if SUBCAT_FALLBACK not in subcats:
                subcats.append(SUBCAT_FALLBACK)
            subtaxonomy[cat] = subcats
            print(f"OK: {', '.join(subcats)}")
        except Exception as e:
            print(f"ОШИБКА: {e}")
            print("Прогресс сохранён. Повтори --subtaxonomy для продолжения.")
            break

        atomic_write(SUBTAXONOMY_FILE, json.dumps(subtaxonomy, ensure_ascii=False, indent=2))

    print(f"\nСохранено: {SUBTAXONOMY_FILE}")
    print("Отредактируй при необходимости, затем запусти --subclassify")
    print_usage_summary()


# ─── --subclassify ────────────────────────────────────────────────────────────

def cmd_subclassify():
    if not SUBTAXONOMY_FILE.exists():
        print("Ошибка: subtaxonomy.json не найден. Сначала запусти --subtaxonomy")
        return

    subtaxonomy = json.loads(SUBTAXONOMY_FILE.read_text(encoding="utf-8"))
    classified = json.loads(CLASSIFIED_FILE.read_text(encoding="utf-8"))

    client = get_client()
    model = get_model_name(client)
    print(f"Модель: {model}\n")

    # Очередь: закладки крупных категорий без назначенной подкатегории
    todo = defaultdict(list)
    for url, bm in classified.items():
        cat = bm["category"]
        if cat in subtaxonomy and "subcategory" not in bm:
            todo[cat].append(bm)

    total_todo = sum(len(v) for v in todo.values())
    if not total_todo:
        print("Все закладки уже распределены по подкатегориям!")
        return
    print(f"К обработке: {total_todo} закладок в {len(todo)} категориях\n")

    done = 0
    for cat in sorted(todo.keys(), key=lambda c: -len(todo[c])):
        bms = todo[cat]
        subcats = subtaxonomy[cat]
        batches = [bms[i : i + BATCH_SIZE] for i in range(0, len(bms), BATCH_SIZE)]
        print(f"[{cat}] — {len(bms)} закладок, {len(batches)} батчей")

        for batch_num, batch in enumerate(batches, 1):
            pct = done / total_todo * 100
            print(f"  [{pct:5.1f}%] Батч {batch_num}/{len(batches)}...", end=" ", flush=True)

            try:
                results = do_classify_batch(
                    client, model, batch, subcats,
                    fallback=SUBCAT_FALLBACK,
                    context=f"Все закладки относятся к категории «{cat}». "
                            f"Нужно распределить их по подкатегориям.\n\n",
                )
                result_map = build_result_map(results)

                missing = len(batch) - sum(1 for i in range(1, len(batch) + 1) if i in result_map)
                if missing > len(batch) // 2:
                    print(f"ВНИМАНИЕ: модель вернула ответы только для {len(batch) - missing} из {len(batch)}")

                for i, bm in enumerate(batch, 1):
                    sub = resolve_category(
                        result_map.get(i), subcats, default=SUBCAT_FALLBACK
                    )
                    classified[bm["url"]]["subcategory"] = sub

                done += len(batch)
                print(f"OK  (+{len(batch)})")

            except Exception as e:
                print(f"ОШИБКА: {e}")
                print("Прогресс сохранён. Повтори --subclassify для продолжения.")
                atomic_write(CLASSIFIED_FILE, json.dumps(classified, ensure_ascii=False, indent=2))
                return

            atomic_write(CLASSIFIED_FILE, json.dumps(classified, ensure_ascii=False, indent=2))
            time.sleep(0.3)

    print(f"\nГотово! Подкатегории назначены.")
    for cat in sorted(subtaxonomy.keys()):
        dist = Counter(
            bm["subcategory"]
            for bm in classified.values()
            if bm["category"] == cat and "subcategory" in bm
        )
        print(f"\n  {cat}:")
        for sub, cnt in sorted(dist.items(), key=lambda x: -x[1]):
            print(f"    {cnt:4d}  {sub}")
    print_usage_summary()


# ─── --build ──────────────────────────────────────────────────────────────────

_node_id = count(4)  # 1–3 зарезервированы под корневые папки


def new_id():
    return str(next(_node_id))


def make_url_node(bm, guid=None):
    # Переиспользуем исходный GUID закладки, если он известен — иначе Chrome
    # Sync видит замену файла как удаление всех старых закладок и создание
    # новых на каждом синхронизированном устройстве.
    return {
        "date_added": bm.get("date_added", "0"),
        "date_last_used": "0",
        "guid": guid or str(uuid.uuid4()),
        "id": new_id(),
        "name": bm["title"],
        "type": "url",
        "url": bm["url"],
    }


def make_folder_node(name, children):
    return {
        "children": children,
        "date_added": "0",
        "date_last_used": "0",
        "date_modified": "0",
        "guid": str(uuid.uuid4()),
        "id": new_id(),
        "name": name,
        "type": "folder",
    }


def cmd_build():
    if not CLASSIFIED_FILE.exists():
        print("Ошибка: classified.json не найден. Сначала запусти --classify")
        return

    classified = json.loads(CLASSIFIED_FILE.read_text(encoding="utf-8"))
    print(f"Загружено {len(classified)} закладок из classified.json\n")

    # Сверка с живым файлом Chrome: все ли уникальные URL классифицированы.
    # BACKUP_FILE — статичный снимок на момент первого --taxonomy, для сверки
    # не годится: живые закладки продолжают меняться всё время работы пайплайна.
    source = BOOKMARKS_PATH
    with open(source, encoding="utf-8") as f:
        raw = json.load(f)
    original = []
    for root_node in raw["roots"].values():
        original.extend(flatten_bookmarks(root_node))
    original_urls = {bm["url"] for bm in original}
    guid_by_url = {bm["url"]: bm["guid"] for bm in original if bm.get("guid")}
    classified_urls = set(classified.keys())

    missing = original_urls - classified_urls
    extra = classified_urls - original_urls
    print(f"Сверка с {source}:")
    print(f"  Уникальных URL в оригинале: {len(original_urls)}")
    print(f"  Классифицировано:           {len(classified_urls)}")
    if missing:
        print(f"  ⚠ ОТСУТСТВУЮТ в classified.json: {len(missing)}")
        for url in list(missing)[:10]:
            print(f"      {url[:100]}")
        if len(missing) > 10:
            print(f"      ... и ещё {len(missing) - 10}")
        print("  Запусти --classify чтобы дообработать их, затем --build снова.")
        return
    if extra:
        print(f"  ℹ В classified.json есть {len(extra)} URL, которых нет в оригинале (удалены из Chrome?) — включаю их в результат")
    print("  ✓ Все закладки на месте, URL не изменены\n")

    # Путь закладки: части категории ("Раздел / Подраздел") + подкатегория.
    # Подкатегория-фолбэк ("Остальное") не создаёт папку — ссылки лежат в родителе.
    tree = {}  # name → {"_urls": [...], "_subs": {...}}

    def tree_node(path_parts):
        level = tree
        node = None
        for part in path_parts:
            node = level.setdefault(part, {"_urls": [], "_subs": {}})
            level = node["_subs"]
        return node

    for bm in classified.values():
        parts = [p.strip() for p in bm["category"].split("/")]
        sub = bm.get("subcategory")
        if sub and sub != SUBCAT_FALLBACK:
            parts.append(sub.strip())
        tree_node(parts)["_urls"].append(bm)

    def build_folders(level):
        nodes = []
        for name in sorted(level.keys()):
            data = level[name]
            children = build_folders(data["_subs"])
            children.extend(
                make_url_node(bm, guid=guid_by_url.get(bm["url"])) for bm in data["_urls"]
            )
            nodes.append(make_folder_node(name, children))
        return nodes

    folder_nodes = build_folders(tree)

    output = {
        "checksum": "",
        "roots": {
            "bookmark_bar": {
                "children": folder_nodes,
                "date_added": "0",
                "date_last_used": "0",
                "date_modified": "0",
                "guid": "0bc5d13f-2cba-5d74-951f-3f233fe6c908",
                "id": "1",
                "name": "Панель закладок",
                "type": "folder",
            },
            "other": {
                "children": [],
                "date_added": "0",
                "date_last_used": "0",
                "date_modified": "0",
                "guid": "82b081ec-3dd3-5b72-9d14-5537c92f67e0",
                "id": "2",
                "name": "Другие закладки",
                "type": "folder",
            },
            "synced": {
                "children": [],
                "date_added": "0",
                "date_last_used": "0",
                "date_modified": "0",
                "guid": "4cf2e351-0e85-532b-bb37-df045d8f8d0f",
                "id": "3",
                "name": "Мобильные закладки",
                "type": "folder",
            },
        },
        "version": 1,
    }

    atomic_write(OUTPUT_FILE, json.dumps(output, ensure_ascii=False, indent=2))

    print(f"Файл сохранён: {OUTPUT_FILE}")
    print_distribution(classified)
    print(f"\nЧтобы применить:")
    print(f"  1. Закрой Chrome")
    print(f'  2. cp "{OUTPUT_FILE.resolve()}" "{BOOKMARKS_PATH}"')
    print(f"  3. Открой Chrome")


# ─── --preview ────────────────────────────────────────────────────────────────

def cmd_preview():
    if not TAXONOMY_FILE.exists():
        print("Ошибка: taxonomy.json не найден. Сначала запусти --taxonomy")
        return

    taxonomy = json.loads(TAXONOMY_FILE.read_text(encoding="utf-8"))

    client = get_client()
    model = get_model_name(client)
    print(f"Модель: {model}\n")

    print("Загружаю закладки...")
    bookmarks = load_and_prepare()

    sample = random.sample(bookmarks, min(50, len(bookmarks)))
    print(f"\nКлассифицирую 50 случайных закладок...\n")

    results = do_classify_batch(client, model, sample, taxonomy)
    result_map = build_result_map(results)

    for i, bm in enumerate(sample, 1):
        category = resolve_category(result_map.get(i), taxonomy)
        title = (bm["title"] or "(без названия)")[:60]
        url = bm["url"][:75]
        print(f"  [{category}]")
        print(f"    {title}")
        print(f"    {url}")
        print()

    print_usage_summary()


# ─── Main ─────────────────────────────────────────────────────────────────────

def run_resumable_step(mode):
    """Запускает classify/subtaxonomy/subclassify через run_until_done.sh —
    в отличие от прямого вызова cmd_*(), переживает обрыв сети / kill
    фонового процесса (авто-resume по прогрессу на диске)."""
    script = Path(__file__).parent / "run_until_done.sh"
    # Через bash, а не напрямую по пути: если репозиторий скачали ZIP-архивом
    # с GitHub (а не git clone), бит на исполнение у .sh-файлов не сохраняется,
    # и прямой запуск упадёт с PermissionError вместо понятной ошибки.
    cmd = ["bash", str(script), mode]
    if PROVIDER != "local":
        cmd += ["--provider", PROVIDER]
    if MODEL_OVERRIDE:
        cmd += ["--model", MODEL_OVERRIDE]
    result = subprocess.run(cmd)
    if result.returncode != 0:
        raise RuntimeError(f"{mode}: run_until_done.sh завершился с ошибкой (код {result.returncode})")


def main():
    parser = argparse.ArgumentParser(
        description="Chrome Bookmarks Sorter — сортировка закладок с помощью LLM",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Режимы:
  --stats        показать статистику текущих закладок (ничего не меняет)
  --taxonomy     сгенерировать категории → run/taxonomy.json
  --preview      протестировать классификацию на 50 случайных закладках
  --classify     классифицировать все закладки → run/classified.json
  --subtaxonomy  сгенерировать подкатегории для крупных категорий → run/subtaxonomy.json
  --subclassify  распределить закладки по подкатегориям (обновляет classified.json)
  --build        собрать итоговый файл → run/Bookmarks
  --all          всё автоматически, включая подкатегории
                 (с паузами после taxonomy и subtaxonomy для проверки;
                 classify/subtaxonomy/subclassify идут через run_until_done.sh
                 и переживают обрыв связи/kill процесса)
        """,
    )
    parser.add_argument("--stats", action="store_true")
    parser.add_argument("--taxonomy", action="store_true")
    parser.add_argument("--preview", action="store_true")
    parser.add_argument("--classify", action="store_true")
    parser.add_argument("--subtaxonomy", action="store_true")
    parser.add_argument("--subclassify", action="store_true")
    parser.add_argument("--build", action="store_true")
    parser.add_argument("--all", action="store_true")
    parser.add_argument(
        "--provider", choices=["local", "openrouter"], default="local",
        help="local (по умолчанию) — любой локальный OpenAI-совместимый сервер "
             "(LM Studio / Ollama / llama.cpp server / vLLM, см. LOCAL_API_URL в .env); "
             "openrouter — облачный API",
    )
    parser.add_argument(
        "--model", default=None,
        help="ID модели (обязателен для --provider openrouter, напр. deepseek/deepseek-chat)",
    )

    args = parser.parse_args()

    load_dotenv()
    global PROVIDER, MODEL_OVERRIDE
    PROVIDER = args.provider
    MODEL_OVERRIDE = args.model

    if args.stats:
        cmd_stats()
    elif args.taxonomy:
        cmd_taxonomy()
    elif args.preview:
        cmd_preview()
    elif args.classify:
        cmd_classify()
    elif args.subtaxonomy:
        cmd_subtaxonomy()
    elif args.subclassify:
        cmd_subclassify()
    elif args.build:
        cmd_build()
    elif args.all:
        cmd_taxonomy()
        input("\nПроверь run/taxonomy.json и нажми Enter для продолжения...")
        run_resumable_step("--classify")
        run_resumable_step("--subtaxonomy")
        input("\nПроверь run/subtaxonomy.json и нажми Enter для продолжения...")
        run_resumable_step("--subclassify")
        cmd_build()
    else:
        parser.print_help()


if __name__ == "__main__":
    main()

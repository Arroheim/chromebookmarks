import json

import pytest

from sort import (
    atomic_write,
    build_result_map,
    deduplicate,
    extract_json_list,
    flatten_bookmarks,
    resolve_category,
)


class TestExtractJsonList:
    def test_plain_array(self):
        assert extract_json_list('["a", "b"]') == ["a", "b"]

    def test_array_wrapped_in_thinking_tags(self):
        text = "<think>рассуждаю...</think>\n[1, 2, 3]"
        assert extract_json_list(text) == [1, 2, 3]

    def test_array_surrounded_by_prose(self):
        text = 'Вот результат:\n[{"id": 1, "category": "Разное"}]\nГотово.'
        assert extract_json_list(text) == [{"id": 1, "category": "Разное"}]

    def test_nested_brackets_tracked_by_depth(self):
        text = '[{"id": 1, "tags": ["a", "b"]}, {"id": 2, "tags": []}]'
        result = extract_json_list(text)
        assert len(result) == 2
        assert result[0]["tags"] == ["a", "b"]

    def test_no_array_raises(self):
        with pytest.raises(ValueError):
            extract_json_list("тут вообще нет json")

    def test_unclosed_array_raises(self):
        with pytest.raises(ValueError):
            extract_json_list('[{"id": 1}')


class TestResolveCategory:
    TAXONOMY = ["Современные игры", "Ретро игры и ретро-техника", "Разное"]

    def test_exact_match(self):
        assert resolve_category("Современные игры", self.TAXONOMY) == "Современные игры"

    def test_case_insensitive_match_returns_canonical_casing(self):
        assert resolve_category("современные игры", self.TAXONOMY) == "Современные игры"

    def test_unique_fuzzy_match(self):
        # "Разное" встречается только в одной категории по подстроке
        assert resolve_category("нечто Разное вообще", self.TAXONOMY) == "Разное"

    def test_ambiguous_fuzzy_match_falls_back_to_default(self):
        # "игры" — подстрока сразу двух категорий, выбор одной был бы произвольным
        assert resolve_category("игры", self.TAXONOMY, default="Разное") == "Разное"

    def test_none_returns_default(self):
        assert resolve_category(None, self.TAXONOMY) == "Разное"

    def test_empty_string_returns_default(self):
        assert resolve_category("   ", self.TAXONOMY) == "Разное"

    def test_unknown_category_returns_default(self):
        assert resolve_category("Совершенно другое", self.TAXONOMY, default="Разное") == "Разное"


class TestDeduplicate:
    def test_keeps_first_occurrence(self):
        bms = [
            {"url": "https://a.com", "title": "first"},
            {"url": "https://b.com", "title": "b"},
            {"url": "https://a.com", "title": "second"},
        ]
        result = deduplicate(bms)
        assert len(result) == 2
        assert [bm["title"] for bm in result] == ["first", "b"]


class TestBuildResultMap:
    def test_normal_list(self):
        results = [{"id": 1, "category": "A"}, {"id": "2", "category": "B"}]
        assert build_result_map(results) == {1: "A", 2: "B"}

    def test_skips_non_dict_entries(self):
        assert build_result_map(["не словарь", {"id": 1, "category": "A"}]) == {1: "A"}

    def test_skips_entries_with_invalid_id(self):
        results = [{"id": "не число", "category": "A"}, {"category": "нет id"}]
        assert build_result_map(results) == {}


class TestFlattenBookmarks:
    def test_captures_guid_for_url_node(self):
        node = {
            "type": "url",
            "name": "Пример",
            "url": "https://example.com",
            "date_added": "123",
            "guid": "abc-guid",
        }
        result = flatten_bookmarks(node)
        assert result == [
            {"title": "Пример", "url": "https://example.com", "date_added": "123", "guid": "abc-guid"}
        ]

    def test_defaults_missing_guid_to_empty_string(self):
        node = {"type": "url", "name": "Без guid", "url": "https://example.com"}
        assert flatten_bookmarks(node)[0]["guid"] == ""

    def test_recurses_into_folder_children(self):
        node = {
            "type": "folder",
            "children": [
                {"type": "url", "name": "A", "url": "https://a.com"},
                {"type": "url", "name": "B", "url": "https://b.com"},
            ],
        }
        result = flatten_bookmarks(node)
        assert [bm["url"] for bm in result] == ["https://a.com", "https://b.com"]


class TestAtomicWrite:
    def test_writes_content_and_leaves_no_tmp_file(self, tmp_path):
        target = tmp_path / "state.json"
        atomic_write(target, json.dumps({"a": 1}))

        assert target.read_text(encoding="utf-8") == json.dumps({"a": 1})
        leftovers = [p for p in tmp_path.iterdir() if p != target]
        assert leftovers == []

    def test_overwrites_existing_file(self, tmp_path):
        target = tmp_path / "state.json"
        target.write_text("старое содержимое", encoding="utf-8")

        atomic_write(target, "новое содержимое")

        assert target.read_text(encoding="utf-8") == "новое содержимое"

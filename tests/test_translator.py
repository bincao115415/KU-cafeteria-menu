import json
from datetime import date, datetime
from unittest.mock import AsyncMock

import pytest

from src.cache import TranslationCache
from src.models import CafeteriaMenu, DaySection, DishRaw
from src.translator import Translator


def _menu_with(dishes: list[str]) -> CafeteriaMenu:
    return CafeteriaMenu(
        cafeteria_id="x",
        cafeteria_name_ko="x", cafeteria_name_zh="x", cafeteria_name_en="x",
        week_start=date(2026, 4, 20),
        days=[DaySection(
            date=date(2026, 4, 20), weekday="MON",
            categories={"식사": [DishRaw(name_ko=n, raw_text=n) for n in dishes]},
        )] + [
            DaySection(date=date(2026, 4, 20 + i), weekday=w, categories={})
            for i, w in enumerate(["TUE", "WED", "THU", "FRI", "SAT", "SUN"], start=1)
        ],
        source_url="https://x/",
        fetched_at=datetime(2026, 4, 20, 10, 30),
    )


@pytest.fixture
def empty_cache(tmp_path):
    p = tmp_path / "t.json"
    p.write_text(json.dumps({"schema_version": 1, "updated_at": "x", "entries": {}}))
    return TranslationCache(path=p)


@pytest.mark.asyncio
async def test_cache_hit_skips_llm(empty_cache):
    empty_cache.set("된장찌개", {
        "zh": "大酱汤", "en": "Soybean Paste Stew",
        "note_zh": None, "note_en": None,
        "learned_at": "2026-04-20", "source": "cached",
        "search_confirmed": True, "confidence": "high",
    })
    empty_cache.new_keys.clear()

    client = AsyncMock()
    t = Translator(client=client, cache=empty_cache)
    out = await t.translate_menu(_menu_with(["된장찌개"]))
    dish = out.days[0].categories["식사"][0]
    assert dish.name_zh == "大酱汤"
    assert dish.is_new is False
    client.chat_json.assert_not_awaited()
    client.chat_reflect.assert_not_awaited()


@pytest.mark.asyncio
async def test_two_pass_confirm(empty_cache):
    client = AsyncMock()
    client.chat_json.return_value = {
        "zh": "大酱汤", "en": "Soybean Paste Stew",
        "note_zh": "韩式豆瓣酱炖豆腐", "note_en": "Korean stew",
    }
    client.chat_reflect.return_value = {"verdict": "confirm"}

    t = Translator(client=client, cache=empty_cache)
    out = await t.translate_menu(_menu_with(["된장찌개"]))
    dish = out.days[0].categories["식사"][0]
    assert dish.name_zh == "大酱汤"
    assert dish.is_new is True
    assert dish.confidence == "high"
    assert empty_cache.get("된장찌개")["search_confirmed"] is False
    assert empty_cache.get("된장찌개")["review_verdict"] == "confirm"


@pytest.mark.asyncio
async def test_two_pass_revise(empty_cache):
    client = AsyncMock()
    client.chat_json.return_value = {
        "zh": "豆酱锅", "en": "Bean Paste Pot",
        "note_zh": "", "note_en": "",
    }
    client.chat_reflect.return_value = {
        "verdict": "revise",
        "revised": {
            "zh": "大酱汤", "en": "Soybean Paste Stew",
            "note_zh": "常用译法", "note_en": "common rendering",
        },
    }
    t = Translator(client=client, cache=empty_cache)
    out = await t.translate_menu(_menu_with(["된장찌개"]))
    dish = out.days[0].categories["식사"][0]
    assert dish.name_zh == "大酱汤"
    assert dish.confidence == "medium"


@pytest.mark.asyncio
async def test_two_pass_no_signal(empty_cache):
    client = AsyncMock()
    client.chat_json.return_value = {
        "zh": "甲", "en": "A",
        "note_zh": None, "note_en": None,
    }
    client.chat_reflect.return_value = {"verdict": "no_signal"}
    t = Translator(client=client, cache=empty_cache)
    out = await t.translate_menu(_menu_with(["된장찌개"]))
    dish = out.days[0].categories["식사"][0]
    assert dish.confidence == "low"
    assert empty_cache.get("된장찌개") is None


@pytest.mark.asyncio
async def test_llm_failure_yields_placeholder(empty_cache):
    client = AsyncMock()
    client.chat_json.side_effect = Exception("upstream boom")
    t = Translator(client=client, cache=empty_cache)
    out = await t.translate_menu(_menu_with(["된장찌개"]))
    dish = out.days[0].categories["식사"][0]
    assert dish.confidence == "failed"
    assert "[translation failed]" in dish.name_zh or "[translation failed]" in dish.name_en
    assert out.errors
    assert empty_cache.get("된장찌개") is None


@pytest.mark.asyncio
async def test_same_dish_across_days_resolved_once(empty_cache):
    """If the same dish shows up on multiple days, only one LLM call pair."""
    client = AsyncMock()
    client.chat_json.return_value = {
        "zh": "大酱汤", "en": "Soybean Paste Stew", "note_zh": None, "note_en": None,
    }
    client.chat_reflect.return_value = {"verdict": "confirm"}

    menu = _menu_with(["된장찌개"])
    menu.days[1] = DaySection(
        date=menu.days[1].date, weekday=menu.days[1].weekday,
        categories={"식사": [DishRaw(name_ko="된장찌개", raw_text="된장찌개")]},
    )
    t = Translator(client=client, cache=empty_cache)
    out = await t.translate_menu(menu)
    assert client.chat_json.await_count == 1
    assert client.chat_reflect.await_count == 1
    assert out.days[0].categories["식사"][0].name_zh == "大酱汤"
    assert out.days[1].categories["식사"][0].name_zh == "大酱汤"


@pytest.mark.asyncio
async def test_compound_menu_line_is_split_before_translation(empty_cache):
    async def chat_json(user: str, *, system: str | None = None):
        if user.startswith("메뉴 줄:"):
            return {"split_after": [1, 2, 3]}
        mapping = {
            "폭찹스테이크덮밥": {"zh": "猪排盖饭", "en": "Pork Chop Rice Bowl", "note_zh": None, "note_en": None},
            "유부장국": {"zh": "油豆腐汤", "en": "Fried Tofu Soup", "note_zh": None, "note_en": None},
            "콩도너츠": {"zh": "豆面甜甜圈", "en": "Bean Donut", "note_zh": None, "note_en": None},
            "단무지": {"zh": "腌萝卜", "en": "Pickled Radish", "note_zh": None, "note_en": None},
        }
        return mapping[user.split(":", 1)[1]]

    client = AsyncMock()
    client.chat_json.side_effect = chat_json
    client.chat_reflect.return_value = {"verdict": "confirm"}

    t = Translator(client=client, cache=empty_cache)
    out = await t.translate_menu(_menu_with(["폭찹스테이크덮밥 유부장국 콩도너츠 단무지"]))
    dishes = out.days[0].categories["식사"]

    assert [d.name_ko for d in dishes] == ["폭찹스테이크덮밥", "유부장국", "콩도너츠", "단무지"]
    assert [d.name_zh for d in dishes] == ["猪排盖饭", "油豆腐清汤", "豆面甜甜圈", "腌萝卜"]


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", [None, "", "   ", [], 123, "[translation failed]"])
@pytest.mark.parametrize("field", ["zh", "en"])
async def test_invalid_bilingual_output_is_not_cached(empty_cache, bad, field):
    client = AsyncMock()
    client.chat_json.return_value = {"zh": "大酱汤", "en": "Soybean Paste Stew", field: bad}
    client.chat_reflect.return_value = {"verdict": "confirm"}
    out = await Translator(client, empty_cache).translate_menu(_menu_with(["된장찌개"]))
    assert out.days[0].categories["식사"][0].confidence == "failed"
    assert out.errors
    assert empty_cache.get("된장찌개") is None


@pytest.mark.asyncio
async def test_invalid_review_revision_preserves_first_pass_at_low_confidence(empty_cache):
    client = AsyncMock()
    client.chat_json.return_value = {"zh": "大酱汤", "en": "Soybean Paste Stew"}
    client.chat_reflect.return_value = {"verdict": "revise", "revised": {"zh": "", "en": None}}
    out = await Translator(client, empty_cache).translate_menu(_menu_with(["된장찌개"]))
    dish = out.days[0].categories["식사"][0]
    assert (dish.name_zh, dish.confidence) == ("大酱汤", "low")
    assert empty_cache.get("된장찌개") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("name,cuts,expected", [
    ("월드셰프-톰카까이 사모사 쌀밥 단무지 배추김치 양배추샐러드", [1, 2, 3, 4, 5],
     ["월드셰프-톰카까이", "사모사", "쌀밥", "단무지", "배추김치", "양배추샐러드"]),
    ("김동욱의  마파두부덮밥 탕수육 계란팟국 해파리냉채", [2, 3, 4],
     ["김동욱의  마파두부덮밥", "탕수육", "계란팟국", "해파리냉채"]),
    ("건탁&진우의 순두부찌개 생선가스&타르타르 채소잡채", [2, 3],
     ["건탁&진우의 순두부찌개", "생선가스&타르타르", "채소잡채"]),
    ("명원&진환이의 육회비빔밥 치킨까스*허니머스타드 배추김치/깍두기", [2, 3],
     ["명원&진환이의 육회비빔밥", "치킨까스*허니머스타드", "배추김치/깍두기"]),
    ("Soybean Paste Stew with Tofu", [], ["Soybean Paste Stew with Tofu"]),
])
async def test_split_positions_preserve_the_actual_source_text(empty_cache, name, cuts, expected):
    client = AsyncMock()
    client.chat_json.return_value = {"split_after": cuts}
    raw = DishRaw(name_ko=name, raw_text=name)
    expanded = await Translator(client, empty_cache)._expand_raw_dish(raw)
    assert [item.name_ko for item in expanded] == expected
    assert all(item.raw_text == name for item in expanded)


@pytest.mark.asyncio
@pytest.mark.parametrize("payload", [
    {"items": ["소고기", "단무지"]}, {}, {"split_after": None},
    {"split_after": [0]}, {"split_after": [4]}, {"split_after": [1, 1]},
    {"split_after": [3, 2]}, {"split_after": [True]}, {"split_after": ["1"]},
    {"split_after": [1.0]}, {"split_after": "1,2"},
])
async def test_invalid_split_keeps_original_menu_and_processes_other_dishes(empty_cache, payload):
    source = "폭찹스테이크덮밥 유부장국 콩도너츠 단무지"
    client = AsyncMock()
    client.chat_json.return_value = payload
    out = await Translator(client, empty_cache).translate_menu(_menu_with([source, "유부장국"]))
    raw, translated = out.days[0].categories["식사"]
    assert (raw.name_ko, raw.name_zh, raw.name_en, raw.confidence) == (source, "", "", "low")
    assert translated.name_zh == "油豆腐清汤"
    assert not out.errors
    assert source not in empty_cache
    assert client.chat_json.await_count == 1
    client.chat_reflect.assert_not_awaited()


@pytest.mark.asyncio
async def test_split_api_failure_remains_a_reported_error(empty_cache):
    client = AsyncMock()
    client.chat_json.side_effect = RuntimeError("upstream boom")
    translator = Translator(client, empty_cache)
    with pytest.raises(RuntimeError, match="upstream boom"):
        await translator.translate_menu(_menu_with(["폭찹스테이크덮밥 유부장국 콩도너츠 단무지"]))
    assert not empty_cache.new_keys


@pytest.mark.asyncio
async def test_low_confidence_cached_translation_is_reviewed_again(empty_cache):
    empty_cache.set("된장찌개", {"zh": "旧译", "en": "Old", "confidence": "low"})
    empty_cache.new_keys.clear()
    client = AsyncMock()
    client.chat_json.return_value = {"zh": "大酱汤", "en": "Soybean Paste Stew"}
    client.chat_reflect.return_value = {"verdict": "confirm"}
    out = await Translator(client, empty_cache).translate_menu(_menu_with(["된장찌개"]))
    assert out.days[0].categories["식사"][0].name_zh == "大酱汤"
    assert out.days[0].categories["식사"][0].is_new is False
    assert not empty_cache.new_keys
    client.chat_reflect.assert_awaited_once()


@pytest.mark.asyncio
async def test_unpublished_categories_are_not_sent_to_translation_model(empty_cache):
    client = AsyncMock()
    menu = _menu_with([])
    menu.cafeteria_id = "science_student"
    menu.days[0].categories = {
        "조식": [DishRaw(name_ko="B 김치수제비 계란말이 쌀밥 배추김치", raw_text="breakfast")],
        "석식": [DishRaw(name_ko="김치찌개", raw_text="dinner not published here")],
    }
    out = await Translator(client, empty_cache).translate_menu(menu)
    assert out.days[0].categories == {}
    client.chat_json.assert_not_awaited()
    client.chat_reflect.assert_not_awaited()
    assert not empty_cache.new_keys

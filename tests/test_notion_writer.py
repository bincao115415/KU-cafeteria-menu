from datetime import date, datetime
from unittest.mock import AsyncMock

import httpx
import pytest
import respx

from src.models import (
    DishTranslated,
    TranslatedCafeteriaMenu,
    TranslatedDaySection,
    TranslatedWeeklyBundle,
)
from src.notion_writer import (
    CAFETERIA_SHORT_ZH,
    NotionWriter,
    _render_dishes_text,
    classify_meal,
    group_into_meals,
)


def _bundle_with_dishes(categories: dict[str, list[DishTranslated]]) -> TranslatedWeeklyBundle:
    day = TranslatedDaySection(
        date=date(2026, 4, 20), weekday="MON", categories=categories
    )
    # anam allows both lunch and dinner with no price — keeps fixtures simple.
    cm = TranslatedCafeteriaMenu(
        cafeteria_id="anam",
        cafeteria_name_ko="안암학사", cafeteria_name_zh="安岩学舍食堂", cafeteria_name_en="Anam",
        week_start=date(2026, 4, 20),
        days=[day],
        source_url="https://example.com/s",
        fetched_at=datetime(2026, 4, 20, 9, 0),
    )
    return TranslatedWeeklyBundle(week_start=date(2026, 4, 20), cafeterias=[cm])


def _no_existing_summary():
    respx.get("https://api.notion.com/v1/blocks/pid/children").mock(
        return_value=httpx.Response(200, json={"results": [], "has_more": False}))


@pytest.mark.asyncio
@respx.mock
async def test_retry_after_lost_state_reuses_weekly_summary_after_pagination():
    title = "2026/04/20 周菜单 · KU 食堂"
    requests = []

    def children(request):
        requests.append(request)
        if request.url.params.get("start_cursor") == "next-page":
            return httpx.Response(200, json={
                "results": [{"id": "existing-summary", "type": "child_page",
                             "child_page": {"title": title}}], "has_more": False,
            })
        return httpx.Response(200, json={
            "results": [{"id": "old-summary", "type": "child_page",
                         "child_page": {"title": "2026/04/13 周菜单 · KU 食堂"}}],
            "has_more": True, "next_cursor": "next-page",
        })

    respx.get("https://api.notion.com/v1/blocks/pid/children").mock(side_effect=children)
    respx.get("https://api.notion.com/v1/pages/existing-summary").mock(
        return_value=httpx.Response(200, json={"url": "https://www.notion.so/existing-summary"}))
    create = respx.post("https://api.notion.com/v1/pages").mock(
        return_value=httpx.Response(200, json={"url": "https://www.notion.so/duplicate"}))
    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as writer:
        url = await writer.build_summary_page(_bundle_with_dishes({}), [])
    assert url == "https://www.notion.so/existing-summary"
    assert len(requests) == 2
    assert requests[0].url.params["page_size"] == "100"
    assert not create.called
    assert not any(call.request.method == "PATCH" for call in respx.calls)


@pytest.mark.asyncio
@respx.mock
async def test_summary_lookup_failure_does_not_create_a_possible_duplicate():
    respx.get("https://api.notion.com/v1/blocks/pid/children").mock(
        return_value=httpx.Response(403, json={"message": "access denied"}))
    create = respx.post("https://api.notion.com/v1/pages").mock(
        return_value=httpx.Response(200, json={"url": "https://www.notion.so/duplicate"}))
    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as writer:
        with pytest.raises(RuntimeError, match="403"):
            await writer.build_summary_page(_bundle_with_dishes({}), [])
    assert not create.called


@pytest.mark.asyncio
@respx.mock
async def test_successful_publication_with_stale_state_does_not_duplicate_rows_or_summary(monkeypatch):
    monkeypatch.setattr("src.notion_writer.resolve_photo_url", lambda *a, **k: None)
    stored_rows = {}
    summary_pages = []

    def query(request):
        import json
        meal = json.loads(request.content)["filter"]["and"][3]["select"]["equals"]
        return httpx.Response(200, json={"results": [{"id": stored_rows[meal]}]
                                        if meal in stored_rows else []})

    def create(request):
        import json
        body = json.loads(request.content)
        if body["parent"].get("database_id"):
            meal = body["properties"]["Meal"]["select"]["name"]
            assert meal not in stored_rows
            stored_rows[meal] = f"row-{len(stored_rows)}"
            return httpx.Response(200, json={"id": stored_rows[meal]})
        summary_pages.append(body)
        return httpx.Response(200, json={"id": "summary", "url": "https://www.notion.so/summary"})

    def children(request):
        return httpx.Response(200, json={"has_more": False, "results": [
            {"id": "summary", "type": "child_page",
             "child_page": {"title": "2026/04/20 周菜单 · KU 食堂"}}
        ] if summary_pages else []})

    respx.post("https://api.notion.com/v1/databases/dbid/query").mock(side_effect=query)
    respx.post("https://api.notion.com/v1/pages").mock(side_effect=create)
    respx.get("https://api.notion.com/v1/blocks/pid/children").mock(side_effect=children)
    respx.get("https://api.notion.com/v1/pages/summary").mock(
        return_value=httpx.Response(200, json={"url": "https://www.notion.so/summary"}))
    updates = [respx.patch(f"https://api.notion.com/v1/pages/row-{i}").mock(
        return_value=httpx.Response(200, json={"id": f"row-{i}"})) for i in range(2)]
    bundle = _bundle_with_dishes({cat: [DishTranslated(name_ko="밥", name_zh="米饭", name_en="Rice")]
                                  for cat in ("중식", "석식")})
    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as writer:
        first = await writer.publish(bundle)
        second = await writer.publish(bundle)
    assert first["meals_inserted"] == 2
    assert second["meals_inserted"] == 0
    assert second["meals_updated"] == 2
    assert first["summary_page_url"] == second["summary_page_url"] == "https://www.notion.so/summary"
    assert len(summary_pages) == 1
    assert all(route.call_count == 1 for route in updates)


def test_classify_meal_by_korean_label():
    assert classify_meal("중식B") == "午餐"
    assert classify_meal("석식") == "晚餐"
    assert classify_meal("석식A") == "晚餐"
    assert classify_meal("파스타/스테이크 코스") == "午餐"


@pytest.mark.asyncio
@pytest.mark.parametrize("outcomes", [["failed"], ["inserted", "failed"],
                                     ["inserted"] * 9 + ["failed"]])
async def test_publish_never_creates_summary_after_any_meal_failure(outcomes):
    bundle = _bundle_with_dishes({})
    # Two meal rows per weekday, with dates and weekday labels kept consistent.
    bundle.cafeterias[0].days = [
        TranslatedDaySection(date=date(2026, 4, 20 + i // 2),
                             weekday=["MON", "TUE", "WED", "THU", "FRI"][i // 2],
                             categories={"석식" if i % 2 else "중식": [
                                 DishTranslated(name_ko="밥", name_zh="米饭", name_en="Rice")]})
        for i in range(len(outcomes))
    ]
    async with NotionWriter(token="tk", database_id="db", parent_page_id="pid") as writer:
        writer.upsert_meal = AsyncMock(side_effect=outcomes)
        writer.build_summary_page = AsyncMock()
        result = await writer.publish(bundle)
    assert result["meals_failed"] == outcomes.count("failed")
    assert result["summary_page_url"] is None
    writer.build_summary_page.assert_not_awaited()


@pytest.mark.asyncio
async def test_publish_empty_bundle_is_not_a_successful_summary():
    async with NotionWriter(token="tk", database_id="db", parent_page_id="pid") as writer:
        writer.build_summary_page = AsyncMock()
        result = await writer.publish(TranslatedWeeklyBundle(week_start=date(2026, 4, 20), cafeterias=[]))
    assert result["summary_page_url"] is None
    writer.build_summary_page.assert_not_awaited()


@pytest.mark.asyncio
@respx.mock
async def test_partial_publish_retry_updates_existing_meal_without_duplicates(monkeypatch):
    _no_existing_summary()
    import json

    monkeypatch.setattr("src.notion_writer.resolve_photo_url", lambda *a, **k: None)
    stored = {}
    summary_pages = []
    fail_dinner_once = True

    def query(request):
        nonlocal fail_dinner_once
        body = json.loads(request.content)
        meal = body["filter"]["and"][3]["select"]["equals"]
        if meal == "晚餐" and fail_dinner_once:
            fail_dinner_once = False
            return httpx.Response(400, json={"message": "write unavailable"})
        return httpx.Response(200, json={"results": [{"id": stored[meal]}] if meal in stored else []})

    def create(request):
        body = json.loads(request.content)
        if body["parent"].get("database_id"):
            meal = body["properties"]["Meal"]["select"]["name"]
            assert meal not in stored, "retry created a duplicate meal"
            stored[meal] = f"row-{len(stored)}"
            return httpx.Response(200, json={"id": stored[meal]})
        summary_pages.append(body)
        return httpx.Response(200, json={"url": "https://www.notion.so/summary"})

    respx.post("https://api.notion.com/v1/databases/dbid/query").mock(side_effect=query)
    respx.post("https://api.notion.com/v1/pages").mock(side_effect=create)
    updated = respx.patch("https://api.notion.com/v1/pages/row-0").mock(
        return_value=httpx.Response(200, json={"id": "row-0"}))
    bundle = _bundle_with_dishes({
        cat: [DishTranslated(name_ko="밥", name_zh="米饭", name_en="Rice")]
        for cat in ("중식", "석식")
    })
    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as writer:
        first = await writer.publish(bundle)
        assert first["meals_inserted"] == 1
        assert first["meals_failed"] == 1
        assert first["summary_page_url"] is None
        assert not summary_pages
        second = await writer.publish(bundle)
    assert second == {"meals_inserted": 1, "meals_updated": 1, "meals_failed": 0,
                      "summary_page_url": "https://www.notion.so/summary"}
    assert len(stored) == 2
    assert len(summary_pages) == 1
    assert updated.call_count == 1


def test_low_confidence_translation_shows_korean_in_rows_and_summary():
    from src.notion_writer import _summary_dish_spans

    bundle = _bundle_with_dishes({"중식": [DishTranslated(
        name_ko="헐랭이수육", name_zh="白切肉", name_en="Boiled Meat", confidence="low")]})
    [meal] = group_into_meals(bundle, lambda *args: None)
    assert "待核对（헐랭이수육）" in _render_dishes_text(meal)
    [dish] = meal["categories"][0]["dishes"]
    text = "".join(span["text"]["content"] for span in _summary_dish_spans(dish))
    assert "待核对（헐랭이수육）" in text


def test_unsplit_line_is_visible_once_and_marked_for_review_in_notion():
    from src.notion_writer import _summary_dish_spans

    original = "월드셰프-톰카까이 사모사 쌀밥 단무지 배추김치 양배추샐러드"
    bundle = _bundle_with_dishes({"중식": [DishTranslated(
        name_ko=original, name_zh="", name_en="", confidence="low")]})
    [meal] = group_into_meals(bundle, lambda *args: None)
    [dish] = meal["categories"][0]["dishes"]
    for text in (_render_dishes_text(meal),
                 "".join(span["text"]["content"] for span in _summary_dish_spans(dish))):
        assert text.count(original) == 1
        assert "原文整行，拆分待核对" in text


@pytest.mark.asyncio
@respx.mock
async def test_summary_failure_retry_updates_rows_and_retries_only_summary_creation(monkeypatch):
    _no_existing_summary()
    monkeypatch.setattr("src.notion_writer.resolve_photo_url", lambda *a, **k: None)
    respx.post("https://api.notion.com/v1/databases/dbid/query").mock(side_effect=[
        httpx.Response(200, json={"results": []}),
        httpx.Response(200, json={"results": []}),
        httpx.Response(200, json={"results": [{"id": "lunch"}]}),
        httpx.Response(200, json={"results": [{"id": "dinner"}]}),
    ])
    created = respx.post("https://api.notion.com/v1/pages").mock(side_effect=[
        httpx.Response(200, json={"id": "lunch"}),
        httpx.Response(200, json={"id": "dinner"}),
        httpx.Response(400, json={"message": "summary rejected"}),
        httpx.Response(200, json={"url": "https://www.notion.so/summary"}),
    ])
    updates = [respx.patch(f"https://api.notion.com/v1/pages/{page}").mock(
        return_value=httpx.Response(200, json={"id": page})) for page in ("lunch", "dinner")]
    bundle = _bundle_with_dishes({cat: [DishTranslated(name_ko="밥", name_zh="米饭", name_en="Rice")]
                                  for cat in ("중식", "석식")})
    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as writer:
        first = await writer.publish(bundle)
        assert first["summary_page_url"] is None
        second = await writer.publish(bundle)
    assert second["summary_page_url"] == "https://www.notion.so/summary"
    assert second["meals_inserted"] == 0
    assert second["meals_updated"] == 2
    assert created.call_count == 4  # Two meal inserts, two summary attempts.
    assert all(route.call_count == 1 for route in updates)


def test_group_splits_lunch_and_dinner():
    dishes_lunch = [DishTranslated(name_ko="김치찌개", name_zh="泡菜汤", name_en="Kimchi Stew")]
    dishes_dinner = [DishTranslated(name_ko="불고기", name_zh="烤肉", name_en="Bulgogi")]
    bundle = _bundle_with_dishes({"중식B": dishes_lunch, "석식": dishes_dinner})

    meals = group_into_meals(bundle, lambda cid, ko, en: None)

    assert len(meals) == 2
    meal_by = {m["meal"]: m for m in meals}
    assert meal_by["午餐"]["dish_count"] == 1
    assert meal_by["晚餐"]["dish_count"] == 1
    assert meal_by["午餐"]["categories"][0]["label_ko"] == "중식B"
    assert meal_by["晚餐"]["categories"][0]["label_ko"] == "석식"


def test_group_filters_hidden_breakfast_categories():
    dishes = [DishTranslated(name_ko="토스트", name_zh="吐司", name_en="Toast")]
    bundle = _bundle_with_dishes({"조식": dishes, "천원의아침": dishes, "아침": dishes})
    assert group_into_meals(bundle, lambda *a, **k: None) == []


def test_group_counts_new_dishes():
    dishes = [
        DishTranslated(name_ko="A", name_zh="A", name_en="A", is_new=True),
        DishTranslated(name_ko="B", name_zh="B", name_en="B", is_new=False),
        DishTranslated(name_ko="C", name_zh="C", name_en="C", is_new=True),
    ]
    bundle = _bundle_with_dishes({"중식B": dishes})
    [meal] = group_into_meals(bundle, lambda *a, **k: None)
    assert meal["dish_count"] == 3
    assert meal["new_count"] == 2


def test_group_confidence_is_worst_case():
    dishes = [
        DishTranslated(name_ko="A", name_zh="A", name_en="A", confidence="high"),
        DishTranslated(name_ko="B", name_zh="B", name_en="B", confidence="low"),
        DishTranslated(name_ko="C", name_zh="C", name_en="C", confidence="medium"),
    ]
    bundle = _bundle_with_dishes({"중식B": dishes})
    [meal] = group_into_meals(bundle, lambda *a, **k: None)
    assert meal["confidence"] == "low"


def test_group_attaches_photo_urls():
    dishes = [
        DishTranslated(name_ko="김치", name_zh="泡菜", name_en="Kimchi"),
        DishTranslated(name_ko="밥", name_zh="米饭", name_en="Rice"),
    ]
    bundle = _bundle_with_dishes({"중식B": dishes})

    def resolver(cid, ko, en):
        return f"https://example.com/{cid}/{ko}.jpg" if ko == "김치" else None

    [meal] = group_into_meals(bundle, resolver)
    photos = [ln["photo_url"] for blk in meal["categories"] for ln in blk["dishes"]]
    assert photos == ["https://example.com/anam/김치.jpg", None]


def test_group_skips_weekend_days():
    sat = TranslatedDaySection(date=date(2026, 4, 25), weekday="SAT", categories={
        "중식B": [DishTranslated(name_ko="A", name_zh="A", name_en="A")]
    })
    cm = TranslatedCafeteriaMenu(
        cafeteria_id="anam",
        cafeteria_name_ko="x", cafeteria_name_zh="x", cafeteria_name_en="x",
        week_start=date(2026, 4, 20), days=[sat],
        source_url="u", fetched_at=datetime(2026, 4, 20, 9, 0),
    )
    bundle = TranslatedWeeklyBundle(week_start=date(2026, 4, 20), cafeterias=[cm])
    assert group_into_meals(bundle, lambda *a, **k: None) == []


def _meal(**overrides):
    base = {
        "week_monday": date(2026, 4, 20),
        "day": "Mon",
        "date": date(2026, 4, 20),
        "cafeteria_id": "anam",
        "cafeteria_name_zh_full": "安岩学舍食堂",
        "cafeteria_name_en_full": "Anam Dormitory Cafeteria",
        "meal": "午餐",
        "categories": [
            {"label_ko": "중식B", "dishes": [
                {"name_ko": "김치찌개", "name_zh": "泡菜汤", "name_en": "Kimchi Stew",
                 "is_new": True, "photo_url": "https://example.com/kimchi.jpg"},
            ]},
        ],
        "dish_count": 1,
        "new_count": 1,
        "confidence": "high",
        "source_url": "https://korea.ac.kr/ko/505",
        "price_krw": None,
    }
    base.update(overrides)
    return base


@pytest.mark.asyncio
@respx.mock
async def test_upsert_meal_inserts_when_not_found():
    respx.post("https://api.notion.com/v1/databases/dbid/query").mock(
        return_value=httpx.Response(200, json={"results": []})
    )
    created = respx.post("https://api.notion.com/v1/pages").mock(
        return_value=httpx.Response(200, json={"id": "new-page-id"})
    )

    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as w:
        result = await w.upsert_meal(_meal())
    assert result == "inserted"
    assert created.called

    body = created.calls.last.request.content.decode()
    assert '"database_id": "dbid"' in body
    assert "午餐" in body
    assert "泡菜汤" in body  # zh name appears in Dishes render
    assert "김치찌개" not in body  # Korean excluded from dish render by design
    assert "★" in body  # is_new marker
    # Regression guard: switching from httpx json= to content=bytes
    # must keep the client's default Content-Type header intact.
    assert created.calls.last.request.headers["content-type"] == "application/json"


@pytest.mark.asyncio
@respx.mock
async def test_upsert_meal_updates_when_found():
    respx.post("https://api.notion.com/v1/databases/dbid/query").mock(
        return_value=httpx.Response(200, json={"results": [{"id": "existing-page-id"}]})
    )
    updated = respx.patch("https://api.notion.com/v1/pages/existing-page-id").mock(
        return_value=httpx.Response(200, json={"id": "existing-page-id"})
    )

    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as w:
        result = await w.upsert_meal(_meal())
    assert result == "updated"
    assert updated.called


@pytest.mark.asyncio
@respx.mock
async def test_upsert_meal_retries_on_429():
    responses = iter([
        httpx.Response(429, headers={"Retry-After": "0"}),
        httpx.Response(200, json={"results": []}),
    ])
    respx.post("https://api.notion.com/v1/databases/dbid/query").mock(
        side_effect=lambda req: next(responses)
    )
    respx.post("https://api.notion.com/v1/pages").mock(
        return_value=httpx.Response(200, json={"id": "p1"})
    )

    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as w:
        result = await w.upsert_meal(_meal())
    assert result == "inserted"


@pytest.mark.asyncio
@respx.mock
async def test_upsert_meal_returns_failed_on_4xx():
    respx.post("https://api.notion.com/v1/databases/dbid/query").mock(
        return_value=httpx.Response(400, json={"message": "bad request"})
    )

    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as w:
        result = await w.upsert_meal(_meal())
    assert result == "failed"


def test_cafeteria_short_zh_covers_all_ids():
    assert set(CAFETERIA_SHORT_ZH) == {
        "science_student", "science_faculty",
        "anam", "sanhak", "student_center",
    }


def test_render_dishes_truncates_over_soft_limit():
    # Build a block whose rendered text will exceed _DISHES_SOFT_LIMIT=2000.
    dishes = [
        {
            "name_ko": "x", "name_zh": "x" * 50, "name_en": "x" * 50,
            "is_new": False, "photo_url": None,
        }
        for _ in range(40)  # ~40 * ~105 chars/line = ~4200 chars
    ]
    meal = _meal(categories=[{"label_ko": "중식B", "dishes": dishes}])
    out = _render_dishes_text(meal)
    assert len(out) <= 2000
    assert "more)" in out  # truncation suffix present


def test_render_dishes_text_includes_price_when_set():
    meal = _meal(price_krw=6000)
    out = _render_dishes_text(meal)
    assert out.startswith("₩6,000")


@pytest.mark.asyncio
@respx.mock
async def test_build_summary_page_creates_expected_blocks():
    _no_existing_summary()
    captured: dict = {}

    def respond(req):
        captured["body"] = req.content.decode()
        return httpx.Response(200, json={
            "id": "summary-page-id",
            "url": "https://www.notion.so/summary-page",
        })

    respx.post("https://api.notion.com/v1/pages").mock(side_effect=respond)

    bundle = _bundle_with_dishes({
        "중식B": [DishTranslated(name_ko="김치찌개", name_zh="泡菜汤", name_en="Kimchi Stew", is_new=True)],
        "석식": [DishTranslated(name_ko="불고기", name_zh="烤肉", name_en="Bulgogi")],
    })
    bundle.new_dish_count = 5
    meals = group_into_meals(bundle, lambda *a, **k: None)

    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as w:
        url = await w.build_summary_page(bundle, meals)

    assert url == "https://www.notion.so/summary-page"
    body = captured["body"]
    # parent points to the user's KU Cafeteria Menu page
    assert '"page_id": "pid"' in body
    # title mentions the Monday date
    assert "2026/04/20" in body
    # no "本周新菜 X 道" callout — the user adds their own hero imagery to the page
    assert "本周新菜" not in body
    # both meal callouts present
    assert "🍚" in body  # lunch
    assert "🌙" in body  # dinner
    assert body.count('"type": "callout"') >= 2
    assert '"type": "toggle"' in body
    # card layout should no longer use Notion simple tables for meal summaries
    assert '"type": "table"' not in body
    assert '"table_width":' not in body
    # table cells omit category labels to stay compact
    assert "【중식B】" not in body
    assert "【석식】" not in body
    # new dish is highlighted more visibly than the old star-only marker
    assert "🆕" in body
    assert "★ /" not in body
    # dish name present in the card body
    assert "泡菜汤" in body and "Kimchi Stew" in body
    # weekday label remains visible in the bullet-list card body
    assert "Mon · 04/20" in body
    # hero image for anam is embedded in the cafeteria section
    assert "heroes/anam.jpg" in body


def test_summary_blocks_respect_notion_block_limits():
    """Realistic 5-cafeteria × 5-day × 2-meal bundle must fit Notion's 100-per-array
    block ceiling (top-level children AND each toggle's children)."""
    from src.notion_writer import _summary_blocks

    cafeterias = []
    for cid, zh in [
        ("science_student", "自然科学校区学生食堂"),
        ("science_faculty", "自然科学校区教职员食堂"),
        ("anam", "安岩学舍食堂"),
        ("sanhak", "产学馆食堂"),
        ("student_center", "学生会馆学生食堂"),
    ]:
        days = []
        for i, wd in enumerate(["MON", "TUE", "WED", "THU", "FRI"]):
            lunch = [DishTranslated(name_ko=f"L{j}", name_zh=f"午{j}", name_en=f"Lunch{j}")
                     for j in range(8)]
            dinner = [DishTranslated(name_ko=f"D{j}", name_zh=f"晚{j}", name_en=f"Dinner{j}")
                      for j in range(8)]
            days.append(TranslatedDaySection(
                date=date(2026, 4, 20 + i), weekday=wd,
                categories={"중식B": lunch, "석식": dinner},
            ))
        cafeterias.append(TranslatedCafeteriaMenu(
            cafeteria_id=cid,
            cafeteria_name_ko=zh, cafeteria_name_zh=zh, cafeteria_name_en=cid,
            week_start=date(2026, 4, 20), days=days,
            source_url="https://example.com", fetched_at=datetime(2026, 4, 20, 9, 0),
        ))
    bundle = TranslatedWeeklyBundle(week_start=date(2026, 4, 20), cafeterias=cafeterias)
    bundle.new_dish_count = 0
    meals = group_into_meals(bundle, lambda *a, **k: None)

    blocks = _summary_blocks(bundle, meals)
    assert len(blocks) <= 100, f"top-level blocks={len(blocks)} exceeds Notion 100 limit"

    for b in blocks:
        children = b.get(b["type"], {}).get("children")
        if children is not None:
            assert len(children) <= 100, (
                f"toggle children={len(children)} exceeds Notion 100 limit"
            )


def test_summary_card_layout_inserts_dividers_between_days():
    from src.notion_writer import _summary_blocks

    days = [
        TranslatedDaySection(
            date=date(2026, 4, 20 + i), weekday=wd,
            categories={"중식B": [DishTranslated(name_ko=f"L{i}", name_zh=f"午{i}", name_en=f"Lunch{i}", is_new=(i == 0))]},
        )
        for i, wd in enumerate(["MON", "TUE"])
    ]
    cm = TranslatedCafeteriaMenu(
        cafeteria_id="science_student",
        cafeteria_name_ko="x", cafeteria_name_zh="自然科学校区学生食堂", cafeteria_name_en="Science Student Cafeteria",
        week_start=date(2026, 4, 20), days=days,
        source_url="https://example.com", fetched_at=datetime(2026, 4, 20, 9, 0),
    )
    bundle = TranslatedWeeklyBundle(week_start=date(2026, 4, 20), cafeterias=[cm])
    blocks = _summary_blocks(bundle, group_into_meals(bundle, lambda *a, **k: None))

    lunch_toggle = next(
        b for b in blocks
        if b["type"] == "toggle" and b["toggle"]["rich_text"][0]["text"]["content"] == "查看每日菜单"
    )
    children = lunch_toggle["toggle"]["children"]
    divider_count = sum(1 for b in children if b["type"] == "divider")
    assert divider_count == 1
    assert any(b["type"] == "bulleted_list_item" for b in children)


@pytest.mark.asyncio
@respx.mock
async def test_build_summary_page_empty_cafeteria_renders_placeholder():
    _no_existing_summary()
    # Cafeteria parses but has no dishes → H2 + italic "本周该食堂未提供数据"
    cm_empty = TranslatedCafeteriaMenu(
        cafeteria_id="anam",
        cafeteria_name_ko="x", cafeteria_name_zh="安岩学舍食堂", cafeteria_name_en="Anam",
        week_start=date(2026, 4, 20), days=[],
        source_url="u", fetched_at=datetime(2026, 4, 20, 9, 0),
    )
    bundle = TranslatedWeeklyBundle(week_start=date(2026, 4, 20), cafeterias=[cm_empty])
    captured: dict = {}

    def respond_empty(req):
        captured["body"] = req.content.decode()
        return httpx.Response(200, json={"url": "u", "id": "i"})

    respx.post("https://api.notion.com/v1/pages").mock(side_effect=respond_empty)
    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as w:
        await w.build_summary_page(bundle, [])

    assert "本周该食堂未提供数据" in captured["body"]
    assert "安岩" in captured["body"]


@pytest.mark.asyncio
@respx.mock
async def test_publish_happy_path(monkeypatch):
    _no_existing_summary()
    monkeypatch.setattr("src.notion_writer.resolve_photo_url", lambda *a, **k: None)
    respx.post("https://api.notion.com/v1/databases/dbid/query").mock(
        return_value=httpx.Response(200, json={"results": []})
    )
    pages_route = respx.post("https://api.notion.com/v1/pages").mock(
        return_value=httpx.Response(200, json={
            "id": "p", "url": "https://www.notion.so/summary",
        })
    )

    bundle = _bundle_with_dishes({
        "중식B": [DishTranslated(name_ko="A", name_zh="A", name_en="A")],
        "석식": [DishTranslated(name_ko="B", name_zh="B", name_en="B")],
    })

    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as w:
        result = await w.publish(bundle)

    assert result["meals_inserted"] == 2
    assert result["meals_updated"] == 0
    assert result["meals_failed"] == 0
    assert result["summary_page_url"] == "https://www.notion.so/summary"
    assert pages_route.call_count == 3  # 2 upserts + 1 summary


@pytest.mark.asyncio
@respx.mock
async def test_publish_aborts_summary_when_all_meals_fail(monkeypatch):
    monkeypatch.setattr("src.notion_writer.resolve_photo_url", lambda *a, **k: None)
    respx.post("https://api.notion.com/v1/databases/dbid/query").mock(
        return_value=httpx.Response(400, json={"message": "boom"})
    )
    pages_route = respx.post("https://api.notion.com/v1/pages").mock(
        return_value=httpx.Response(200, json={"id": "p", "url": "u"})
    )
    bundle = _bundle_with_dishes({
        "중식B": [DishTranslated(name_ko="A", name_zh="A", name_en="A")],
        "석식": [DishTranslated(name_ko="B", name_zh="B", name_en="B")],
    })

    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as w:
        result = await w.publish(bundle)

    assert result["meals_failed"] == 2
    assert result["meals_inserted"] == 0
    assert result["summary_page_url"] is None
    assert pages_route.call_count == 0


@pytest.mark.asyncio
@respx.mock
async def test_publish_suppresses_summary_even_when_only_one_of_four_meals_fails(monkeypatch):
    # A partial write must stay retryable regardless of the failure percentage.
    monkeypatch.setattr("src.notion_writer.resolve_photo_url", lambda *a, **k: None)
    query_responses = iter([
        httpx.Response(400, json={"message": "boom"}),  # first meal upsert fails
        httpx.Response(200, json={"results": []}),
        httpx.Response(200, json={"results": []}),
        httpx.Response(200, json={"results": []}),
    ])
    respx.post("https://api.notion.com/v1/databases/dbid/query").mock(
        side_effect=lambda req: next(query_responses)
    )
    respx.post("https://api.notion.com/v1/pages").mock(
        return_value=httpx.Response(200, json={"id": "p", "url": "https://www.notion.so/s"})
    )

    # Build 4 meals across 2 days (2 cafeterias × 2 days would be simpler, but
    # _bundle_with_dishes gives 1 day × 1 cafeteria so we expand inline).
    days = [
        TranslatedDaySection(date=date(2026, 4, 20 + i), weekday=wd, categories={
            "중식B": [DishTranslated(name_ko=f"L{i}", name_zh=f"L{i}", name_en=f"L{i}")],
            "석식": [DishTranslated(name_ko=f"D{i}", name_zh=f"D{i}", name_en=f"D{i}")],
        })
        for i, wd in enumerate(["MON", "TUE"])
    ]
    cm = TranslatedCafeteriaMenu(
        cafeteria_id="anam",
        cafeteria_name_ko="x", cafeteria_name_zh="安岩学舍食堂", cafeteria_name_en="Anam",
        week_start=date(2026, 4, 20), days=days,
        source_url="u", fetched_at=datetime(2026, 4, 20, 9, 0),
    )
    bundle = TranslatedWeeklyBundle(week_start=date(2026, 4, 20), cafeterias=[cm])

    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as w:
        result = await w.publish(bundle)

    assert result["meals_failed"] == 1
    assert result["meals_inserted"] == 3
    assert result["summary_page_url"] is None


@pytest.mark.asyncio
@respx.mock
async def test_publish_returns_none_summary_url_when_summary_build_raises(monkeypatch):
    _no_existing_summary()
    # Upserts succeed, but summary /pages call returns 4xx →
    # build_summary_page raises → publish swallows, returns summary_page_url=None.
    monkeypatch.setattr("src.notion_writer.resolve_photo_url", lambda *a, **k: None)
    respx.post("https://api.notion.com/v1/databases/dbid/query").mock(
        return_value=httpx.Response(200, json={"results": []})
    )
    pages_responses = iter([
        httpx.Response(200, json={"id": "m1"}),  # upsert 1
        httpx.Response(200, json={"id": "m2"}),  # upsert 2
        httpx.Response(400, json={"message": "summary blew up"}),  # summary
    ])
    respx.post("https://api.notion.com/v1/pages").mock(
        side_effect=lambda req: next(pages_responses)
    )
    bundle = _bundle_with_dishes({
        "중식B": [DishTranslated(name_ko="A", name_zh="A", name_en="A")],
        "석식": [DishTranslated(name_ko="B", name_zh="B", name_en="B")],
    })

    async with NotionWriter(token="tk", database_id="dbid", parent_page_id="pid") as w:
        result = await w.publish(bundle)

    assert result["meals_inserted"] == 2
    assert result["meals_failed"] == 0
    assert result["summary_page_url"] is None

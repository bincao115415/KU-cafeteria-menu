from datetime import date
from pathlib import Path

import pytest

from src.parser import parse_cafeteria_page

FIX = Path(__file__).parent / "fixtures"
EMPTY = FIX / "sample_menu_page.html"
WITH_DISHES = FIX / "sample_menu_with_dishes.html"


def _parse(html: str):
    return parse_cafeteria_page(
        html,
        cafeteria_id="songnim",
        cafeteria_name_ko="수당삼양패컬티하우스 송림",
        cafeteria_name_zh="修堂三养教员俱乐部 松林",
        cafeteria_name_en="Sudang-Samyang Faculty House Songnim",
        source_url="https://www.korea.ac.kr/ko/503/subview.do",
    )


def test_parse_returns_seven_days():
    menu = _parse(EMPTY.read_text(encoding="utf-8"))
    assert len(menu.days) == 7
    assert [d.weekday for d in menu.days] == ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"]


def test_parse_week_start_is_monday():
    menu = _parse(EMPTY.read_text(encoding="utf-8"))
    assert menu.week_start.weekday() == 0
    assert menu.week_start == date(2026, 4, 20)


def test_parse_empty_page_yields_no_dishes():
    menu = _parse(EMPTY.read_text(encoding="utf-8"))
    for day in menu.days:
        total = sum(len(v) for v in day.categories.values())
        assert total == 0, f"day {day.date} should have no dishes"


def test_parse_with_dishes_extracts_them():
    menu = _parse(WITH_DISHES.read_text(encoding="utf-8"))
    mon = menu.days[0]
    assert mon.weekday == "MON"
    assert mon.date == date(2026, 4, 20)
    meal = mon.categories.get("식사", [])
    names = [d.name_ko for d in meal]
    assert "된장찌개" in names
    assert "김치볶음밥" in names
    cook = mon.categories.get("요리", [])
    assert [d.name_ko for d in cook] == ["제육볶음"]


def test_parse_dish_day_only_has_matching_days_filled():
    menu = _parse(WITH_DISHES.read_text(encoding="utf-8"))
    # Monday has dishes; Tue-Sun should be empty per fixture
    tue = menu.days[1]
    assert sum(len(v) for v in tue.categories.values()) == 0


def test_parse_cafeteria_metadata_set():
    menu = _parse(EMPTY.read_text(encoding="utf-8"))
    assert menu.cafeteria_id == "songnim"
    assert menu.cafeteria_name_ko == "수당삼양패컬티하우스 송림"
    assert menu.source_url.endswith("503/subview.do")


def test_parse_filters_price_origin_and_side_menu_lines():
    html = """
    <table>
      <tbody>
        <tr>
          <th>2026.04.27. <br>( 월 )</th>
          <td>조식</td>
          <td></td>
          <td>
            돈가스 컵밥<br>
            or 삼각김밥 세트<br>
            ₩1,000<br>
            (우육:호주산)<br>
            (사이드메뉴: 소떡소떡)
          </td>
          <td>-</td>
        </tr>
      </tbody>
    </table>
    """
    menu = _parse(html)
    names = [d.name_ko for d in menu.days[0].categories["조식"]]
    assert names == ["돈가스 컵밥", "삼각김밥 세트", "소떡소떡"]


def test_parse_filters_unavailable_marker_line():
    html = """
    <table>
      <tbody>
        <tr>
          <th>2026.04.27. <br>( 월 )</th>
          <td>석식</td>
          <td></td>
          <td>미운영</td>
          <td>-</td>
        </tr>
      </tbody>
    </table>
    """
    menu = _parse(html)
    assert menu.days[0].categories["석식"] == []


def test_parse_filters_unavailable_marker_after_or_prefix():
    html = """
    <table>
      <tbody>
        <tr>
          <th>2026.04.27. <br>( 월 )</th>
          <td>석식</td>
          <td></td>
          <td>or 미운영</td>
          <td>-</td>
        </tr>
      </tbody>
    </table>
    """
    menu = _parse(html)
    assert menu.days[0].categories["석식"] == []


def test_actual_sanhak_bilingual_dinner_keeps_only_korean_source():
    menu = _parse((FIX / "sanhak_bilingual_menu.html").read_text(encoding="utf-8"))
    assert menu.week_start == date(2026, 11, 30)
    dishes = menu.days[0].categories["석식"]
    assert [dish.name_ko for dish in dishes] == [
        "고기짬뽕덮밥 계란파국 땅콩맛동산깐풍기 가지야채볶음 요구르트 포기김치 깍두기 그린샐러드",
    ]
    assert dishes[0].raw_text == dishes[0].name_ko


def test_actual_sanhak_retains_second_lunch_option_after_rowspan():
    menu = _parse((FIX / "sanhak_bilingual_menu.html").read_text(encoding="utf-8"))
    assert [dish.name_ko for dish in menu.days[0].categories["중식B"]] == [
        "차돌순두부찌개 메추리알곤약조림 감자채볶음 비타민겉절이 흑미밥 배추김치/깍두기 마카로니과 그린샐러드 아이스티",
    ]
    assert sum(len(dishes) for dishes in menu.days[0].categories.values()) == 3


@pytest.mark.parametrize("content,expected", [
    ("김치찌개<br>Kimchi Stew<br>쌀밥<br>Steamed Rice", ["김치찌개", "쌀밥"]),
    ("Kimchi Stew<br>김치찌개", ["김치찌개"]),
    ("김치찌개<br>쌀밥", ["김치찌개", "쌀밥"]),
    ("LA갈비<br>BBQ치킨<br>LA Galbi<br>BBQ Chicken", ["LA갈비", "BBQ치킨"]),
    ("Curry Rice<br>Green Salad", ["Curry Rice", "Green Salad"]),
    ("Hamburger Steak<br>(우육:호주산)", ["Hamburger Steak"]),
])
def test_menu_language_selection_preserves_dishes(content, expected):
    html = f"""<table><tbody><tr>
      <th>2026.11.30. ( 월 )</th><td>중식</td><td></td>
      <td>{content}</td><td>-</td>
    </tr></tbody></table>"""
    menu = _parse(html)
    assert [dish.name_ko for dish in menu.days[0].categories["중식"]] == expected


def test_korean_in_one_cell_does_not_remove_english_only_meal_in_another():
    html = """<table><tbody>
      <tr><th rowspan="2">2026.11.30. ( 월 )</th>
        <td>중식</td><td></td><td>김치찌개<br>Kimchi Stew</td><td>-</td></tr>
      <tr><td>석식</td><td></td><td>Curry Rice<br>Green Salad</td><td>-</td></tr>
    </tbody></table>"""
    menu = _parse(html)
    assert [d.name_ko for d in menu.days[0].categories["중식"]] == ["김치찌개"]
    assert [d.name_ko for d in menu.days[0].categories["석식"]] == ["Curry Rice", "Green Salad"]

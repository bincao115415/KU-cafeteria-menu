import json
import subprocess

import pytest

from src.cache import StateFile, TranslationCache, git_commit_and_push


def _entry(**over) -> dict:
    base = {
        "zh": "大酱汤",
        "en": "Soybean Paste Stew",
        "note_zh": None,
        "note_en": None,
        "learned_at": "2026-04-20",
        "source": "deepseek-two-pass",
        "search_confirmed": True,
        "confidence": "high",
    }
    base.update(over)
    return base


@pytest.fixture
def tmp_cache(tmp_path):
    p = tmp_path / "translations.json"
    p.write_text(json.dumps({"schema_version": 1, "updated_at": "x", "entries": {}}))
    return TranslationCache(path=p)


def test_cache_get_miss_returns_none(tmp_cache):
    assert tmp_cache.get("된장찌개") is None


def test_cache_set_and_get(tmp_cache):
    tmp_cache.set("된장찌개", _entry())
    hit = tmp_cache.get("된장찌개")
    assert hit["zh"] == "大酱汤"


def test_cache_persist_writes_to_disk(tmp_cache, tmp_path):
    tmp_cache.set("A", _entry(zh="甲", en="A"))
    tmp_cache.persist()
    disk = json.loads((tmp_path / "translations.json").read_text())
    assert disk["entries"]["A"]["zh"] == "甲"
    assert disk["updated_at"] != "x"  # updated timestamp changed


def test_cache_new_keys_tracked(tmp_cache):
    tmp_cache.set("A", _entry(zh="甲", en="A"))
    assert "A" in tmp_cache.new_keys


def test_cache_existing_entries_loaded(tmp_path):
    p = tmp_path / "t.json"
    p.write_text(json.dumps({
        "schema_version": 1, "updated_at": "x",
        "entries": {"된장찌개": _entry()},
    }))
    c = TranslationCache(path=p)
    assert c.get("된장찌개")["zh"] == "大酱汤"
    assert "된장찌개" not in c.new_keys  # preexisting, not newly learned


def test_cache_get_applies_manual_override_to_legacy_entry(tmp_path):
    p = tmp_path / "t.json"
    p.write_text(json.dumps({
        "schema_version": 1,
        "updated_at": "x",
        "entries": {
            "1회용김": _entry(
                zh="紫菜包饭",
                en="Gimbap",
                note_zh="old wrong value",
                note_en="old wrong value",
                confidence="medium",
            )
        },
    }, ensure_ascii=False))
    c = TranslationCache(path=p)
    hit = c.get("1회용김")
    assert hit["zh"] == "即食海苔"
    assert hit["en"] == "Roasted Seaweed Pack"
    assert hit["confidence"] == "high"
    assert hit["source"].endswith("+manual-override")

    second_hit = c.get("1회용김")
    assert second_hit["source"] == hit["source"]


def test_state_read_and_write(tmp_path):
    p = tmp_path / "state.json"
    p.write_text(json.dumps({"last_sent_week": None, "last_run_at": None, "status": "idle"}))
    s = StateFile(path=p)
    assert s.status == "idle"
    assert s.last_sent_week is None
    s.update(last_sent_week="2026-04-20", status="done", last_run_at="2026-04-20T10:30:00+09:00")
    s.persist()
    disk = json.loads(p.read_text())
    assert disk["status"] == "done"
    assert disk["last_sent_week"] == "2026-04-20"


@pytest.mark.parametrize("key,zh,en,confidence", [
    ("불닭볶음우동", "韩式辣鸡风味炒乌冬面", "Buldak Stir-fried Udon", "high"),
    ("하이라이스", "日式洋风烩饭", "Hayashi Rice", "high"),
    ("하와이안로코모코", "夏威夷肉饼煎蛋盖饭", "Hawaiian Loco Moco", "high"),
    ("헐랭이수육", "白切肉（헐랭이，待核对）", "Boiled Meat (헐랭이; needs review)", "low"),
])
def test_glossary_corrections_replace_legacy_mistranslations(tmp_cache, key, zh, en, confidence):
    tmp_cache.set(key, _entry(zh="错误旧译", en="Wrong old translation"))
    hit = tmp_cache.get(key)
    assert (hit["zh"], hit["en"], hit["confidence"]) == (zh, en, confidence)
    assert hit["search_confirmed"] is False


@pytest.mark.parametrize("entry", [
    _entry(zh=""), _entry(en=None), _entry(zh=[]),
    _entry(en="[translation failed]"), _entry(confidence="failed"), _entry(confidence="unknown"),
])
def test_invalid_cached_values_are_retranslated(tmp_cache, entry):
    tmp_cache.set("된장찌개", entry)
    assert tmp_cache.get("된장찌개") is None


def test_model_review_does_not_claim_external_source_verification(tmp_cache):
    tmp_cache.set("된장찌개", _entry(search_confirmed=True))
    assert tmp_cache.get("된장찌개")["search_confirmed"] is False


def test_real_git_rejected_stale_runner_cannot_overwrite_committed_success(tmp_path):
    def git(repo, *args):
        return subprocess.run(["git", "-C", str(repo), *args],
                              check=True, capture_output=True, text=True).stdout

    remote = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)
    seed = tmp_path / "seed"
    seed.mkdir()
    git(seed, "init", "-b", "main")
    git(seed, "config", "user.name", "Menu Test")
    git(seed, "config", "user.email", "menu-test@example.com")
    (seed / "state.json").write_text(json.dumps({"status": "failed"}))
    git(seed, "add", "state.json")
    git(seed, "commit", "-m", "initial")
    git(seed, "remote", "add", "origin", str(remote))
    git(seed, "push", "-u", "origin", "main")

    runners = []
    for name in ("first", "stale"):
        runner = tmp_path / name
        subprocess.run(["git", "clone", "--branch", "main", str(remote), str(runner)],
                       check=True, capture_output=True)
        git(runner, "config", "user.name", "Menu Test")
        git(runner, "config", "user.email", "menu-test@example.com")
        runners.append(runner)

    first, stale = runners
    (first / "state.json").write_text(json.dumps({"status": "done", "last_sent_week": "2026-11-30"}))
    assert git_commit_and_push([first / "state.json"], "successful run", first) is True
    (stale / "state.json").write_text(json.dumps({"status": "failed", "last_run_at": "later"}))
    assert git_commit_and_push([stale / "state.json"], "stale failed run", stale) is False
    committed = json.loads(git(seed, "--git-dir", str(remote), "show", "main:state.json"))
    assert committed == {"status": "done", "last_sent_week": "2026-11-30"}

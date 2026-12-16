"""简繁与语言判定。"""

from pathlib import Path

from app.plugins.rawbegone import lang
from app.plugins.rawbegone.subtitles import parse_ass, parse_srt


def _srt(fixtures_dir: Path, name: str) -> list[str]:
    return parse_srt((fixtures_dir / name).read_text(encoding="utf-8"))


def test_pair_table_is_large_and_disjoint():
    assert len(lang.SIMP_CHARS) >= 150
    assert not lang.SIMP_CHARS & lang.TRAD_CHARS


def test_simplified_paragraph(fixtures_dir):
    analysis = lang.analyze_chinese(_srt(fixtures_dir, "simp.srt"))
    assert analysis.result == lang.ZH_HANS
    assert analysis.simp > 10 and analysis.trad == 0


def test_traditional_paragraph(fixtures_dir):
    assert lang.classify_chinese(_srt(fixtures_dir, "trad.srt")) == lang.ZH_HANT


def test_simp_trad_bilingual_is_mixed(fixtures_dir):
    lines = []
    for simp, trad in zip(_srt(fixtures_dir, "simp.srt"), _srt(fixtures_dir, "trad.srt"), strict=True):
        lines += [simp, trad]
    assert lang.classify_chinese(lines) == lang.ZH_MIXED


def test_english_is_not_simplified(fixtures_dir):
    lines = _srt(fixtures_dir, "eng.srt") * 2
    analysis = lang.analyze_chinese(lines)
    assert analysis.result == lang.NON_CHINESE
    assert analysis.script == "英文"


def test_japanese_is_not_chinese(fixtures_dir):
    lines = parse_ass((fixtures_dir / "japanese.ass").read_text(encoding="utf-8")) * 3
    analysis = lang.analyze_chinese(lines)
    assert analysis.result == lang.NON_CHINESE
    assert analysis.script == "日文"


def test_japanese_kanji_only_lines_do_not_count_as_chinese():
    # 纯日文字幕中零星的纯汉字行（会社説明会、時間）不应被判为中文
    lines = ["今日はいい天気ですね。お前は何を言っているんだ？俺たちはもう戻れない。"] * 8
    lines += ["会社説明会時間東京駅国学来会説明時間会社東京駅国学来会説明時間会社東京駅国学来"]
    assert lang.classify_chinese(lines) == lang.NON_CHINESE


def test_chinese_japanese_bilingual_passes(fixtures_dir):
    lines = parse_ass((fixtures_dir / "bilingual_zh_ja.ass").read_text(encoding="utf-8"))
    assert lang.classify_chinese(lines) == lang.ZH_HANS


def test_short_text_is_insufficient():
    assert lang.classify_chinese("你好，再见。") == lang.INSUFFICIENT
    assert lang.classify_chinese("") == lang.INSUFFICIENT


def test_cjk_and_kana_ratio():
    assert lang.cjk_ratio("中文abc") == 2 / 5
    assert lang.cjk_ratio("") == 0.0
    assert lang.kana_ratio("ありがとう") == 1.0


def test_tag_hint():
    assert lang.tag_hint("chi", "简体中文") == lang.ZH_HANS
    assert lang.tag_hint("chi", "繁體中文") == lang.ZH_HANT
    assert lang.tag_hint("zh-Hant", "") == lang.ZH_HANT
    assert lang.tag_hint("chs", "") == lang.ZH_HANS
    assert lang.tag_hint("chi", "简繁双语") == lang.ZH_MIXED
    assert lang.tag_hint("chi", "") == "zh"
    assert lang.tag_hint("eng", "English") == "other"
    assert lang.tag_hint("und", "") is None
    # 单词中包含 sc/tc 字母时不应误判
    assert lang.tag_hint("eng", "Scene Description") == "other"

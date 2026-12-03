"""Unit tests for pure-Python multi-standard clause citation extraction."""

from __future__ import annotations

import pytest

from core.extract.clause_citations import (
    ClauseCitation,
    build_standard_matcher,
    extract_clause_citations,
    normalize_standard_key,
)


@pytest.fixture
def sample_matcher():
    editions = [
        {"edition_id": "京建发〔2010〕272号", "standard_id": "JJF_2010_272"},
        {"edition_id": "DB11/T 637-2024", "standard_id": "DB11_637"},
        {"edition_id": "DB11/ 637-2015", "standard_id": "DB11_637"},
        {"edition_id": "GB 50023-2009", "standard_id": "GB50023"},
        {"edition_id": "GB 50292-2015", "standard_id": "GB50292"},
        {"edition_id": "DB11/ 509-2017", "standard_id": "DB11_509"},
        {"edition_id": "DB11/T 509-2025", "standard_id": "DB11_509"},
        {"edition_id": "DB11/T 1190.1-2015", "standard_id": "DB11_T_1190_1"},
        {"edition_id": "JGJ/T 152-2019", "standard_id": "JGJ_T_152"},
        {"edition_id": "京房地修字〔1999〕第930号", "standard_id": "JFDXZ_1999_930"},
        {"edition_id": "CECS 252-2019", "standard_id": "CECS_252"},
    ]
    aliases = [
        {"alias": "京建发〔2010〕272号", "standard_id": "JJF_2010_272", "edition_id": "京建发〔2010〕272号"},
        {"alias": "京建发[2010]272号", "standard_id": "JJF_2010_272", "edition_id": "京建发〔2010〕272号"},
        {"alias": "京建发【2010】272号", "standard_id": "JJF_2010_272", "edition_id": "京建发〔2010〕272号"},
        {"alias": "272号", "standard_id": "JJF_2010_272", "edition_id": "京建发〔2010〕272号"},
        {"alias": "北京市住宅专项维修资金使用审核标准", "standard_id": "JJF_2010_272", "edition_id": "京建发〔2010〕272号"},
        {"alias": "DB11/T 637-2024", "standard_id": "DB11_637", "edition_id": "DB11/T 637-2024"},
        {"alias": "DB11/ 637-2015", "standard_id": "DB11_637", "edition_id": "DB11/ 637-2015"},
        {"alias": "房屋结构综合安全性鉴定标准", "standard_id": "DB11_637", "edition_id": None},
        {"alias": "建筑抗震鉴定标准", "standard_id": "GB50023", "edition_id": None},
        {"alias": "民用建筑可靠性鉴定标准", "standard_id": "GB50292", "edition_id": None},
        {"alias": "DB11/509-2017", "standard_id": "DB11_509", "edition_id": "DB11/ 509-2017"},
        {"alias": "房屋建筑修缮工程定案和施工质量验收规程", "standard_id": "DB11_509", "edition_id": None},
        {"alias": "北京市城镇住宅楼房大、中修定案标准", "standard_id": "JFDXZ_1999_930", "edition_id": "京房地修字〔1999〕第930号"},
        {"alias": "T/CECS 252-2019", "standard_id": "CECS_252", "edition_id": "CECS 252-2019"},
    ]
    return build_standard_matcher(aliases=aliases, editions=editions)


def test_supported_cite_kinds_and_formats(sample_matcher):
    text = (
        "依据《房屋结构综合安全性鉴定标准》DB11/T 637-2024第11.1.1条、第11.2节、"
        "表3.2.4及表4.2-1、表A.0.1和附录A，以及附录B.1.2条、C.2.1条、第4.5.1款、4.5.2条，"
        "并参考4.6节和附录A.1.2。"
    )
    cites = extract_clause_citations(text, matcher=sample_matcher)
    got = {(c.cite_kind, c.clause_no, c.table_no, c.edition_id) for c in cites}

    assert ("clause", "11.1.1", None, "DB11/T 637-2024") in got
    assert ("section", "11.2", None, "DB11/T 637-2024") in got
    assert ("section", "4.6", None, "DB11/T 637-2024") in got
    assert ("table", None, "3.2.4", "DB11/T 637-2024") in got
    assert ("table", None, "4.2-1", "DB11/T 637-2024") in got
    assert ("table", None, "A.0.1", "DB11/T 637-2024") in got
    assert ("clause", "附录A", None, "DB11/T 637-2024") in got
    assert ("clause", "B.1.2", None, "DB11/T 637-2024") in got
    assert ("clause", "C.2.1", None, "DB11/T 637-2024") in got
    assert ("clause", "4.5.1", None, "DB11/T 637-2024") in got
    assert ("clause", "4.5.2", None, "DB11/T 637-2024") in got
    assert ("clause", "A.1.2", None, "DB11/T 637-2024") in got
    assert all(c.attribution_status == "resolved" for c in cites)
    assert all(c.raw_snippet for c in cites)


def test_enumerations_ranges_and_chinese_clauses(sample_matcher):
    text = (
        "1. 符合《北京市住宅专项维修资金使用审核标准》（京建发【2010】272号）"
        "第4.5.1、4.5.2条、第4.3.1条、第4.3.2条及第3.2.1~3.2.3条和4.6.1、4.6.2条。\n"
        "2. 符合《北京市城镇住宅楼房大、中修定案标准》京房地修字（1999）第930号"
        "第四条第7款、第十五条、十六条及第二十条第1款。"
    )
    cites = extract_clause_citations(text, matcher=sample_matcher)
    by_ed = [(c.edition_id, c.clause_no) for c in cites]

    for cno in ("4.5.1", "4.5.2", "4.3.1", "4.3.2", "3.2.1", "3.2.2", "3.2.3", "4.6.1", "4.6.2"):
        assert ("京建发〔2010〕272号", cno) in by_ed
    for cno in ("第四条", "第十五条", "第十六条", "第二十条"):
        assert ("京房地修字〔1999〕第930号", cno) in by_ed


def test_appendix_table_and_nested_appendix_edge_cases(sample_matcher):
    text = (
        "依据DB11/T 637-2024附录A第A.1.2条、附录F的相关规定以及附录C表C.0.1。"
    )
    cites = extract_clause_citations(text, matcher=sample_matcher)
    got = [(c.cite_kind, c.clause_no, c.table_no) for c in cites]
    assert ("clause", "A.1.2", None) in got
    assert ("clause", "附录F", None) in got
    assert ("table", None, "C.0.1") in got
    # 附录A第A.1.2条 and 附录C表C.0.1 should not emit redundant 附录A / 附录C
    assert ("clause", "附录A", None) not in got
    assert ("clause", "附录C", None) not in got


def test_multi_standard_same_sentence_and_cross_sentence(sample_matcher):
    text = (
        "该屋面渗漏符合《房屋建筑修缮工程定案和施工质量验收规程》（DB11/509-2017）第9.2.5条第1款，"
        "且符合《北京市住宅专项维修资金使用审核标准》（京建发[2010]272号）中第2.3条第1款和4.3.1条；"
        "另依据GB 50023-2009第4.1.2条判定不满足抗震要求。"
    )
    cites = extract_clause_citations(
        text,
        matcher=sample_matcher,
        bound_edition_ids=["DB11/T 637-2024", "GB 50292-2015"],
    )
    pairs = {(c.edition_id, c.clause_no) for c in cites}
    assert pairs == {
        ("DB11/ 509-2017", "9.2.5"),
        ("京建发〔2010〕272号", "2.3"),
        ("京建发〔2010〕272号", "4.3.1"),
        ("GB 50023-2009", "4.1.2"),
    }


def test_same_sentence_anchor_overrides_multi_bound_and_fallbacks(sample_matcher):
    bound = ["DB11/T 637-2024", "GB 50023-2009"]

    # 1. Same-sentence anchor overrides multiple bound standards
    c1 = extract_clause_citations(
        "依据《民用建筑可靠性鉴定标准》GB 50292-2015第5.2.1条评定。",
        matcher=sample_matcher,
        bound_edition_ids=bound,
    )
    assert len(c1) == 1
    assert c1[0].edition_id == "GB 50292-2015"
    assert c1[0].attribution_status == "resolved"

    # 2. Trailing single anchor in the same sentence resolves
    c_trail = extract_clause_citations(
        "第4.5.1条（参见DB11/T 637-2024）。",
        matcher=sample_matcher,
        bound_edition_ids=bound,
    )
    assert len(c_trail) == 1
    assert c_trail[0].edition_id == "DB11/T 637-2024"
    assert c_trail[0].attribution_status == "resolved"

    # 3. Yearless anchor disambiguated by bound_edition_ids
    c_yearless = extract_clause_citations(
        "依据《房屋结构综合安全性鉴定标准》第11.2.1条。",
        matcher=sample_matcher,
        bound_edition_ids=["DB11/ 637-2015", "GB 50023-2009"],
    )
    assert len(c_yearless) == 1
    assert c_yearless[0].edition_id == "DB11/ 637-2015"
    assert c_yearless[0].attribution_status == "resolved"

    # 4. Multi-bound fallback without same-sentence anchor -> ambiguous
    c_amb = extract_clause_citations(
        "不符合第4.2.1条及表4.2-1要求。",
        matcher=sample_matcher,
        bound_edition_ids=bound,
    )
    assert len(c_amb) == 2
    assert all(c.edition_id is None and c.attribution_status == "ambiguous" for c in c_amb)

    # 5. Single-bound fallback -> resolved
    c_single = extract_clause_citations(
        "不符合第5.2.1条规定。",
        matcher=sample_matcher,
        bound_edition_ids=["GB 50292-2015"],
    )
    assert len(c_single) == 1
    assert c_single[0].edition_id == "GB 50292-2015"
    assert c_single[0].attribution_status == "resolved"

    # 6. Zero-bound fallback -> edition_missing
    c_zero = extract_clause_citations(
        "不符合第5.2.1条规定。",
        matcher=sample_matcher,
        bound_edition_ids=[],
    )
    assert len(c_zero) == 1
    assert c_zero[0].edition_id is None
    assert c_zero[0].attribution_status == "edition_missing"

    # 7. Unknown standard anchor in sentence -> edition_missing (does not silently fall back)
    c_unknown = extract_clause_citations(
        "依据《某未知结构检测规程》JG/T 999-2025第3.1.4条。",
        matcher=sample_matcher,
        bound_edition_ids=["GB 50292-2015"],
    )
    assert len(c_unknown) == 1
    assert c_unknown[0].edition_id is None
    assert c_unknown[0].attribution_status == "edition_missing"


def test_standard_anchored_bare_clause_numbers(sample_matcher):
    c1 = extract_clause_citations("依据京建发〔2010〕272号4.5.1。", matcher=sample_matcher)
    assert [(c.edition_id, c.clause_no) for c in c1] == [("京建发〔2010〕272号", "4.5.1")]

    c2 = extract_clause_citations("依据京建发〔2010〕272号4.5.1、4.5.2。", matcher=sample_matcher)
    assert [(c.edition_id, c.clause_no) for c in c2] == [
        ("京建发〔2010〕272号", "4.5.1"),
        ("京建发〔2010〕272号", "4.5.2"),
    ]

    c3 = extract_clause_citations("依据DB11/509-2017第9.2.5的规定。", matcher=sample_matcher)
    assert [(c.edition_id, c.clause_no) for c in c3] == [("DB11/ 509-2017", "9.2.5")]


def test_anti_false_positive_boundaries(sample_matcher):
    noisy_text = (
        "检测日期为2024.06.24（2024.6.24及2024年6月24日复核），"
        "依据DB11/T 1190.1-2015、JGJ/T 152-2019、GB/T 1.1及DB11/T 637-2024（2024.10.01实施）。"
        "现场测得墙体裂缝宽0.25mm（±0.05），柱截面300×300mm，1.5×2.0，层高3.2m，"
        "荷载3.5kN，强度[15.8，16.5]MPa，倾斜率1/1000，含水率0.3%，设防8度（0.20g），"
        "采用PKPM软件V1.5.0版计算，位于朝阳区某路272号楼，裂缝共5条，均值2.35。"
        "详情见报告4.2节表4.2-1及报告正文6.2节，见正文第9.2.3节。"
    )
    cites = extract_clause_citations(
        noisy_text,
        matcher=sample_matcher,
        bound_edition_ids=["DB11/T 637-2024"],
    )
    assert cites == []


def test_no_auto_slash_t_fabrication(sample_matcher):
    # DB11/T 637-2015 is NOT DB11/ 637-2015 when not aliased in the matcher
    cites = extract_clause_citations(
        "依据《房屋结构综合安全性鉴定标准》DB11/T 637-2015第5.1.1条。",
        matcher=sample_matcher,
        bound_edition_ids=["DB11/T 637-2024"],
    )
    assert len(cites) == 1
    assert cites[0].edition_id is None
    assert cites[0].attribution_status == "edition_missing"


def test_default_seeds_fallback():
    cites = extract_clause_citations(
        "依据《建筑抗震鉴定标准》GB 50023-2009第5.2.1条。",
    )
    assert len(cites) == 1
    assert isinstance(cites[0], ClauseCitation)
    assert cites[0].edition_id == "GB 50023-2009"
    assert cites[0].clause_no == "5.2.1"
    assert cites[0].attribution_status == "resolved"


def test_table_followed_by_clause_no_overlap_truncation(sample_matcher):
    cites = extract_clause_citations(
        "依据DB11/T 637-2024表3.2.4及第11.2.9条进行评定。",
        matcher=sample_matcher,
    )
    assert [(c.cite_kind, c.clause_no, c.table_no, c.edition_id) for c in cites] == [
        ("table", None, "3.2.4", "DB11/T 637-2024"),
        ("clause", "11.2.9", None, "DB11/T 637-2024"),
    ]

    cites2 = extract_clause_citations(
        "依据DB11/T 637-2024表 3.2.4、11.2.9条和表4.2-1进行评定。",
        matcher=sample_matcher,
    )
    assert [(c.cite_kind, c.clause_no, c.table_no) for c in cites2] == [
        ("table", None, "3.2.4"),
        ("clause", "11.2.9", None),
        ("table", None, "4.2-1"),
    ]


def test_short_unbracketed_nouns_not_matched_as_anchors():
    editions = [
        {"edition_id": "GB/T 21086-2007", "standard_id": "GB_T_21086"},
        {"edition_id": "GB 50292-2015", "standard_id": "GB50292"},
        {"edition_id": "GB 50096-2011", "standard_id": "GB50096"},
        {"edition_id": "DB11/T 637-2024", "standard_id": "DB11_637"},
    ]
    aliases = [
        {"alias": "建筑幕墙", "standard_id": "GB_T_21086", "edition_id": "GB/T 21086-2007"},
        {"alias": "民用可标", "standard_id": "GB50292", "edition_id": None},
        {"alias": "住宅设计", "standard_id": "GB50096", "edition_id": "GB 50096-2011"},
        {"alias": "建筑抗震鉴定标准", "standard_id": "GB50023", "edition_id": None},
    ]
    matcher = build_standard_matcher(aliases=aliases, editions=editions)

    # Unbracketed short nouns must NOT override bound standard or act as anchors
    c_noun = extract_clause_citations(
        "建筑幕墙存在渗漏，依据第3.1.2条规定进行评估。",
        matcher=matcher,
        bound_edition_ids=["DB11/T 637-2024"],
    )
    assert len(c_noun) == 1
    assert c_noun[0].edition_id == "DB11/T 637-2024"
    assert c_noun[0].attribution_status == "resolved"

    c_abbr = extract_clause_citations(
        "参考民用可标和住宅设计经验，不符合第3.1.2条要求。",
        matcher=matcher,
        bound_edition_ids=[],
    )
    assert len(c_abbr) == 1
    assert c_abbr[0].edition_id is None
    assert c_abbr[0].attribution_status == "edition_missing"

    # Bracketed 《建筑幕墙》 and explicit code GB/T 21086-2007 DO resolve
    c_bracket = extract_clause_citations(
        "依据《建筑幕墙》第3.1.2条及GB/T 21086-2007第4.2.1条。",
        matcher=matcher,
        bound_edition_ids=["DB11/T 637-2024"],
    )
    assert [(c.edition_id, c.clause_no) for c in c_bracket] == [
        ("GB/T 21086-2007", "3.1.2"),
        ("GB/T 21086-2007", "4.2.1"),
    ]


def test_normalize_standard_key_brackets_and_spaces():
    expected = "京建发[2010]272号"
    for raw in (
        "京建发〔2010〕272号",
        "京建发【2010】272号",
        "京建发（2010）272号",
        "京建发(2010) 272号",
        " 京建发［２０１０］２７２号 ",
    ):
        assert normalize_standard_key(raw) == expected

    # /T presence vs absence must be preserved
    assert normalize_standard_key("DB11/ T 637-2024") == "DB11/T637-2024"
    assert normalize_standard_key("DB11/ 637-2015") == "DB11/637-2015"
    assert normalize_standard_key("DB11/T637-2024") != normalize_standard_key("DB11/637-2024")


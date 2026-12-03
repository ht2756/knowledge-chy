"""Regression tests for unmasked building/address display, archive events, and purpose confirmation."""

from __future__ import annotations

from uuid import uuid4

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.main import create_app
from core.questions import (
    extract_facts_from_user_text,
    normalize_fact_answer,
    plan_questions,
    resolve_tracks_for_purpose,
)
from tests.wave04.conftest import seed_s7_environment


def test_purpose_slot_planning_and_track_resolution() -> None:
    plan_pending = plan_questions(
        tracks=["repair_fund"],
        facts=[
            {
                "question_id": "q_assessment_purpose",
                "fact_key": "assessment.purpose_type",
                "verify_status": "pending",
            }
        ],
        intent="new_case",
    )
    assert plan_pending.mode == "purpose_clarification"
    assert [q.question_id for q in plan_pending.questions] == ["q_assessment_purpose"]

    val, status = normalize_fact_answer("q_assessment_purpose", "房屋安全鉴定")
    assert val == "房屋安全鉴定"
    assert status == "confirmed"
    tracks, intent_override = resolve_tracks_for_purpose(val, fallback=["repair_fund"])
    assert tracks == ["safety"]
    assert intent_override is None


def test_extract_facts_and_skip_redundant_questions() -> None:
    text_input = "1995年砖混结构，承重墙有超过1.5mm的裂缝，持续扩展，没有掉块"
    extracted = extract_facts_from_user_text(text_input, tracks=["safety"])
    facts = [
        {
            "question_id": qid,
            "fact_key": fkey,
            "fact_value": {"value": val},
            "verify_status": st,
        }
        for qid, fkey, val, st in extracted
    ]
    extracted_keys = {f["fact_key"]: f["fact_value"]["value"] for f in facts}
    assert extracted_keys["repair.active_falling_risk"] == "否"
    assert extracted_keys["building.build_year_era"] == "1990_2001"
    assert extracted_keys["building.structure_type"] == "砖混结构"
    assert extracted_keys["damage.part"] == "承重墙"
    assert extracted_keys["damage.load_bearing_part"] == "承重墙"
    assert extracted_keys["damage.involves_load_bearing"] == "是"
    assert extracted_keys["crack.width_bin"] == ">1.5mm"
    assert extracted_keys["damage.trend"] == "持续扩展"
    assert "assessment.purpose_type" not in extracted_keys

    # Without explicit purpose in text, ask q_assessment_purpose first
    plan = plan_questions(
        tracks=["safety"],
        facts=facts,
        intent="new_case",
        skip_subject_confirmation=True,
    )
    assert [q.question_id for q in plan.questions] == ["q_assessment_purpose"]

    # After user answers assessment.purpose_type, skip already-extracted slots and only ask remaining gap
    plan_with_purpose = plan_questions(
        tracks=["safety"],
        facts=[
            *facts,
            {
                "question_id": "q_assessment_purpose",
                "fact_key": "assessment.purpose_type",
                "fact_value": {"value": "房屋安全鉴定"},
                "verify_status": "confirmed",
            },
        ],
        intent="new_case",
        skip_subject_confirmation=True,
    )
    assert [q.question_id for q in plan_with_purpose.questions] == ["q_damage_extent_bin"]

    val_skip, status_skip = normalize_fact_answer("q_assessment_purpose", "不知道")
    assert val_skip == "不知道"
    assert status_skip == "unknown"
    tracks_skip, _ = resolve_tracks_for_purpose(val_skip, fallback=["repair_fund"])
    assert tracks_skip == ["repair_fund"]

    plan_after = plan_questions(
        tracks=["safety"],
        facts=[
            {
                "question_id": "q_assessment_purpose",
                "fact_key": "assessment.purpose_type",
                "verify_status": "confirmed",
            }
        ],
        intent="new_case",
    )
    assert plan_after.mode == "tier1_mandatory"
    assert plan_after.questions[0].question_id == "q_active_falling_risk"


def test_unmasked_building_display_history_events_and_purpose_api(
    isolated_pg,
    reset_runtime_caches,
) -> None:
    engine, db_url = isolated_pg
    reset_runtime_caches(
        DATABASE_URL=db_url,
        INTERNAL_UNMASKED_MODE="true",
        WAVE04_PROTOTYPE_ENABLED="true",
    )

    with engine.begin() as conn:
        env_data = seed_s7_environment(conn)
        bid_a = int(env_data["building_a_id"])
        zhuang_a = conn.execute(
            text("SELECT zhuang_id FROM buildings WHERE building_id = :bid"),
            {"bid": bid_a},
        ).scalar_one()
        conn.execute(
            text(
                """
                UPDATE published_timeline_snapshot
                SET project_type = '专项维修',
                    appraisal_name = '安全评估',
                    appraisal_type = 'zhuanxiang'
                WHERE building_id = :bid
                """
            ),
            {"bid": bid_a},
        )

    app = create_app()
    client = TestClient(app)
    login = client.post(
        "/api/v1/auth/login",
        json={"username": "org01029", "password": "Pilot01029!"},
    )
    assert login.status_code == 200, login.text

    # 1. Unmasked building search shows building_code without address initially
    b_resp = client.get("/api/v1/buildings", params={"q": zhuang_a})
    assert b_resp.status_code == 200, b_resp.text
    items = b_resp.json()["items"]
    match_a = next(it for it in items if int(it["building_id"]) == bid_a)
    assert match_a["building_code"] == zhuang_a
    assert match_a["display_name"] == f"编号 {zhuang_a}"
    assert match_a["short_alias"] == f"编号 {zhuang_a}"

    # 2. When address is populated later, display_name switches to "address（编号 code）"
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE buildings SET address = :addr, address_norm = :anorm WHERE building_id = :bid"),
            {"addr": "测试街道1号院2号楼", "anorm": "测试街道1号院2号楼", "bid": bid_a},
        )
    b_resp_addr = client.get("/api/v1/buildings", params={"q": "测试街道1号院"})
    assert b_resp_addr.status_code == 200, b_resp_addr.text
    match_addr = next(it for it in b_resp_addr.json()["items"] if int(it["building_id"]) == bid_a)
    assert match_addr["address"] == "测试街道1号院2号楼"
    assert match_addr["display_name"] == f"测试街道1号院2号楼（编号 {zhuang_a}）"

    # 3. Ambiguous start asks q_assessment_purpose, returns detailed chronological events,
    #    and dynamically updates tracks when confirmed
    created = client.post(
        "/api/v1/cases",
        json={
            "building_id": bid_a,
            "tracks": ["repair_fund"],
            "case_mode": "new_case",
            "initial_description": "外墙有裂缝",
            "purpose_ambiguous": True,
        },
    )
    assert created.status_code == 201, created.text
    cdata = created.json()
    case_id = int(cdata["case_id"])
    conv = client.post(f"/api/v1/cases/{case_id}/conversations").json()
    conv_id = int(conv["conversation_id"])

    turn1 = client.post(
        f"/api/v1/conversations/{conv_id}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "new_case",
            "text": "外墙有裂缝",
            "expected_fact_version": int(conv["fact_version"]),
        },
    )
    assert turn1.status_code == 200, turn1.text
    t1 = turn1.json()
    assert t1["status"] == "asking"
    assert t1["questions"][0]["question_id"] == "q_assessment_purpose"
    assert "【规则核查与缺证判断】" not in t1["answer"]
    events = t1["sections_preview"]["history_playback"]["events"]
    assert len(events) >= 1
    assert events[0]["project_type"] == "专项维修"
    assert events[0]["appraisal_name"] == "安全评估"
    assert events[0]["appraisal_type"] == "zhuanxiang"

    # Confirm purpose = 房屋安全鉴定 -> switches case tracks to ["safety"]
    turn2 = client.post(
        f"/api/v1/cases/{case_id}/facts/confirm",
        json={
            "question_id": "q_assessment_purpose",
            "value": "房屋安全鉴定",
            "expected_fact_version": int(t1["fact_version"]),
            "conversation_id": conv_id,
        },
    )
    assert turn2.status_code == 200, turn2.text
    t2 = turn2.json()
    assert t2["questions"][0]["question_id"] == "q_active_falling_risk"

    detail = client.get(f"/api/v1/cases/{case_id}").json()
    assert detail["tracks"] == ["safety"]
    assert detail["display_name"] == f"测试街道1号院2号楼（编号 {zhuang_a}）"

    # Cross-org isolation must still hold
    other = TestClient(app)
    assert other.post("/api/v1/auth/login", json={"username": "org01047", "password": "Pilot01047!"}).status_code == 200
    assert other.get(f"/api/v1/cases/{case_id}").status_code == 404

    # 4. Collaborative internal mode does NOT halt Q&A on emergency phrasing
    emg_case = client.post(
        "/api/v1/cases",
        json={
            "building_id": bid_a,
            "tracks": ["safety"],
            "case_mode": "new_case",
            "initial_description": "外墙正在掉块，做房屋安全鉴定",
        },
    ).json()
    emg_cid = int(emg_case["case_id"])
    emg_conv = client.post(f"/api/v1/cases/{emg_cid}/conversations").json()
    emg_turn = client.post(
        f"/api/v1/conversations/{int(emg_conv['conversation_id'])}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "new_case",
            "text": "外墙正在掉块，做房屋安全鉴定",
            "expected_fact_version": int(emg_conv["fact_version"]),
        },
    )
    assert emg_turn.status_code == 200, emg_turn.text
    et = emg_turn.json()
    assert et["status"] == "asking"
    assert len(et["questions"]) >= 1
    assert "停止取证型追问" not in et["answer"]
    assert all("停止取证型追问" not in str(tr.get("reason_detail") or "") for tr in et["inference"])

    # 5. Unbound history_playback stays unbound until user provides building code/address in chat
    unbound_case = client.post(
        "/api/v1/cases",
        json={
            "building_id": None,
            "tracks": ["repair_fund"],
            "case_mode": "history_playback",
            "initial_description": "请帮我查询历史检测档案",
        },
    ).json()
    ub_cid = int(unbound_case["case_id"])
    assert unbound_case["building_id"] is None
    ub_conv = client.post(f"/api/v1/cases/{ub_cid}/conversations").json()
    ub_t1 = client.post(
        f"/api/v1/conversations/{int(ub_conv['conversation_id'])}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "history_playback",
            "text": "请帮我查询历史检测档案",
            "expected_fact_version": int(ub_conv["fact_version"]),
        },
    ).json()
    assert "未绑定" in ub_t1["answer"]
    assert ub_t1["sections_preview"]["history_playback"]["events"] == []

    # User replies with zhuang_a -> automatically binds building and loads its history
    ub_t2 = client.post(
        f"/api/v1/conversations/{int(ub_conv['conversation_id'])}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "auto",
            "text": f"查询 {zhuang_a}",
            "expected_fact_version": int(ub_t1["fact_version"]),
        },
    )
    assert ub_t2.status_code == 200, ub_t2.text
    ub_t2_json = ub_t2.json()
    assert ub_t2_json["intent"] == "history_playback"
    assert len(ub_t2_json["sections_preview"]["history_playback"]["events"]) >= 1
    assert client.get(f"/api/v1/cases/{ub_cid}").json()["building_id"] == bid_a

    # 6. Extract-first Q&A + preliminary severity estimate + Excel 5-column conclusion (/c/163 flow)
    s_desc = "1995年砖混结构，承重墙有超过1.5mm的裂缝，持续扩展，没有掉块，需要做房屋安全鉴定。"
    s_case = client.post(
        "/api/v1/cases",
        json={
            "building_id": None,
            "tracks": ["safety"],
            "case_mode": "new_case",
            "initial_description": s_desc,
        },
    ).json()
    s_cid = int(s_case["case_id"])
    s_conv = client.post(f"/api/v1/cases/{s_cid}/conversations").json()
    s_t1 = client.post(
        f"/api/v1/conversations/{int(s_conv['conversation_id'])}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "new_case",
            "text": s_desc,
            "expected_fact_version": int(s_conv["fact_version"]),
        },
    )
    assert s_t1.status_code == 200, s_t1.text
    s_t1_json = s_t1.json()
    assert s_t1_json["fact_version"] >= 8
    assert [q["question_id"] for q in s_t1_json["questions"]] == ["q_damage_extent_bin"]

    s_t2 = client.post(
        f"/api/v1/cases/{s_cid}/facts/confirm",
        json={
            "question_id": "q_damage_extent_bin",
            "value": "局部单点",
            "expected_fact_version": int(s_t1_json["fact_version"]),
            "conversation_id": int(s_conv["conversation_id"]),
        },
    )
    assert s_t2.status_code == 200, s_t2.text
    s_t2_json = s_t2.json()
    assert s_t2_json["questions"] == []
    assert s_t2_json["status"] == "answered"
    safety_inf = s_t2_json["inference"][0]
    assert safety_inf["track"] == "safety"
    assert safety_inf["tendency_grade"] in {"Asu", "Bsu", "Csu", "Dsu"}
    assert safety_inf["n_eff"] > 0
    assert safety_inf["distribution"]

    excel = s_t2_json["sections_preview"].get("excel_conclusion")
    assert isinstance(excel, dict)
    for field in (
        "damage_and_inspection",
        "conclusion_code",
        "conclusion_name",
        "conclusion_explanation",
        "rating_result",
        "suggestion_conclusion",
    ):
        assert excel.get(field)
    assert "鉴定结论-现场检查检测情况及主要损坏" not in s_t2_json["answer"]
    assert "现场检查检测情况及主要损坏" in s_t2_json["answer"]
    assert "验算评级结果" in s_t2_json["answer"]
    assert "处理建议结论" in s_t2_json["answer"]

    # 7. Describing structural damage WITHOUT stating appraisal purpose asks q_assessment_purpose first
    amb_desc = "1995年砖混结构，承重墙有超过1.5mm的裂缝，持续扩展，没有掉块"
    amb_case = client.post(
        "/api/v1/cases",
        json={
            "building_id": None,
            "tracks": ["repair_fund"],
            "case_mode": "new_case",
            "initial_description": amb_desc,
        },
    ).json()
    amb_cid = int(amb_case["case_id"])
    amb_conv = client.post(f"/api/v1/cases/{amb_cid}/conversations").json()
    amb_t1 = client.post(
        f"/api/v1/conversations/{int(amb_conv['conversation_id'])}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "new_case",
            "text": amb_desc,
            "expected_fact_version": int(amb_conv["fact_version"]),
        },
    )
    assert amb_t1.status_code == 200, amb_t1.text
    amb_t1_json = amb_t1.json()
    assert [q["question_id"] for q in amb_t1_json["questions"]] == ["q_assessment_purpose"]
    amb_t2 = client.post(
        f"/api/v1/cases/{amb_cid}/facts/confirm",
        json={
            "question_id": "q_assessment_purpose",
            "value": "房屋安全鉴定",
            "expected_fact_version": int(amb_t1_json["fact_version"]),
            "conversation_id": int(amb_conv["conversation_id"]),
        },
    )
    assert amb_t2.status_code == 200, amb_t2.text
    assert [q["question_id"] for q in amb_t2.json()["questions"]] == ["q_damage_extent_bin"]

    # 8. Global all-permission account ('*') sees all orgs/scopes and inference scans >300 buildings
    with engine.begin() as conn:
        import hashlib
        salt = "00112233445566778899aabbccddeeff"
        digest = hashlib.pbkdf2_hmac("sha256", b"AdminAll123!", bytes.fromhex(salt), 260000).hex()
        conn.execute(
            text(
                """
                INSERT INTO users(username, password_hash, org_code, role, active)
                VALUES ('admin_all', :ph, '*', 'analyst', true)
                """
            ),
            {"ph": f"pbkdf2_sha256$260000${salt}${digest}"},
        )
        # Re-scope building_b to org01047 and confirm org01029 still cannot see it, while '*' sees all
        bid_b = int(env_data["building_b_id"])
        conn.execute(
            text("UPDATE published_timeline_snapshot SET org_scope = 'unassigned', org_code = NULL WHERE building_id = :bid"),
            {"bid": bid_b},
        )
        pub_id = int(conn.execute(text("SELECT publish_id FROM governance_publish WHERE status='published' ORDER BY publish_id DESC LIMIT 1")).scalar_one())
        # Insert 320 extra mapped safety snapshot buildings to verify >300 & >30 corpus matching
        base_bid = 90000
        for idx in range(320):
            ebid = base_bid + idx
            conn.execute(
                text(
                    """
                    INSERT INTO buildings(building_id, zhuang_id, unique_code, address, structure_type, build_year, org_code)
                    VALUES (:bid, :zid, :ucode, :addr, '砖混结构', 1995, '01099')
                    ON CONFLICT (building_id) DO NOTHING
                    """
                ),
                {"bid": ebid, "zid": f"Z{ebid}", "ucode": f"U{ebid}", "addr": f"测试全库路段{idx}号"},
            )
            conn.execute(
                text(
                    """
                    INSERT INTO published_timeline_snapshot(
                        publish_id, batch_id, building_id, inspection_id, org_scope, org_code, track,
                        sheet, row_no, source_file, source_sha256,
                        grade_code, grade_raw, mapping_status, mapping_version, damage_desc, suggestion, payload
                    ) VALUES (
                        :pid, 1, :bid, :iid, 'assigned', '01099', 'safety',
                        'Sheet1', :rno, 'test.xlsx', '0000',
                        'Bsu', 'Bsu级', 'mapped', 'v1', '承重墙裂缝', '建议局部加固并定期检查', '[]'::jsonb
                    )
                    """
                ),
                {"pid": pub_id, "bid": ebid, "iid": f"insp_{ebid}", "rno": 10000 + idx},
            )

    # Scoped org01029 cannot see unassigned bid_b
    assert client.get(f"/api/v1/buildings/{bid_b}/timeline").status_code == 404

    admin_client = TestClient(app)
    assert admin_client.post("/api/v1/auth/login", json={"username": "admin_all", "password": "AdminAll123!"}).status_code == 200
    assert admin_client.get(f"/api/v1/buildings/{bid_b}/timeline").status_code == 200
    all_b = admin_client.get("/api/v1/buildings", params={"q": "Z90319", "limit": 50}).json()["items"]
    assert len(all_b) == 1 and all_b[0]["building_code"] == "Z90319"

    # Full-corpus inference scans all >300 matching buildings instead of capping at 30/300
    full_case = admin_client.post(
        "/api/v1/cases",
        json={
            "building_id": None,
            "tracks": ["safety"],
            "case_mode": "new_case",
            "initial_description": "1995年砖混结构，承重墙有超过1.5mm的裂缝，需要做房屋安全鉴定",
        },
    ).json()
    full_conv = admin_client.post(f"/api/v1/cases/{int(full_case['case_id'])}/conversations").json()
    full_t1 = admin_client.post(
        f"/api/v1/conversations/{int(full_conv['conversation_id'])}/messages",
        json={
            "client_msg_id": str(uuid4()),
            "intent": "new_case",
            "text": "1995年砖混结构，承重墙有超过1.5mm的裂缝，需要做房屋安全鉴定",
            "expected_fact_version": int(full_conv["fact_version"]),
        },
    ).json()
    assert full_t1["inference"][0]["sample_count"] >= 320

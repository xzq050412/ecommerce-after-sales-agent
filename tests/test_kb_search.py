from as_agent.rag.bm25_index import get_policy_doc, search_policy, tokenize


def test_tokenize_mixes_ascii_and_chinese_bigrams():
    tokens = tokenize("7天无理由 BMI 30")
    assert "bmi" in tokens and "30" in tokens
    assert "无理" in tokens and "理由" in tokens


def test_price_protection_period_query_hits_period_doc(session):
    results = search_policy(session, "价保周期 家电 30 天 价保")
    assert results
    assert results[0]["doc_id"] == "POL-PP-002"


def test_no_reason_query_hits_no_reason_doc(session):
    results = search_policy(session, "七天无理由 168 小时 运费")
    assert results
    top_ids = [r["doc_id"] for r in results[:3]]
    assert "POL-RET-001" in top_ids


def test_price_protection_formula_query(session):
    results = search_policy(session, "价保 计算公式 下单时基准价 申请时基准价 已价保金额")
    assert results
    assert results[0]["doc_id"] == "POL-PP-001"
    assert "单件价保金额" in results[0]["content"]


def test_category_filter_returns_category_or_general_docs(session):
    results = search_policy(session, "生鲜 不支持 七天无理由 退货", category="生鲜")
    assert results
    assert all(r["category"] in ("生鲜", "全品类") for r in results)
    assert any(r["doc_id"] in ("POL-CAT-009", "POL-RET-002") for r in results)


def test_unmatched_query_returns_empty(session):
    assert search_policy(session, "zzqqxx qqq wxcvbn") == []


def test_get_policy_doc(session):
    doc = get_policy_doc(session, "POL-PP-001")
    assert doc is not None
    assert "单件价保金额" in doc["content"]
    assert doc["chunks"] and doc["chunks"][0]["chunk_index"] == 0
    assert get_policy_doc(session, "POL-NOPE") is None

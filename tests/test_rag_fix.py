def test_get_product_accepts_name_and_returns_policy_doc_id(fresh_db):
    from as_agent.db import base as db_base
    from as_agent.domain.queries import get_product

    with db_base.session_scope() as s:
        by_sku = get_product(s, "SKU-0013")
        by_name = get_product(s, "雀巢咖啡速溶 100 条")
        partial = get_product(s, "戴森 V12 吸尘器")
        missing = get_product(s, "完全不存在的商品XYZ")
    assert by_sku and by_name
    assert by_name["product_id"] == "SKU-0013"
    assert by_name["policy_doc_id"] == "POL-PRD-013"
    assert by_name["unit_price_cents"] == 8900
    assert partial and partial["product_id"] == "SKU-0004" and partial["policy_doc_id"] == "POL-PRD-004"
    assert missing is None
    # SKU without a product doc still resolves but policy_doc_id is None
    with db_base.session_scope() as s:
        no_doc = get_product(s, "富安娜全棉四件套 1.8m")
    assert no_doc and no_doc["product_id"] == "SKU-0049" and no_doc["policy_doc_id"] is None

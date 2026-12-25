"""ORM models. All money amounts are integer cents (分) to avoid float errors."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, ForeignKey, Integer, LargeBinary, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    name: Mapped[str] = mapped_column(String(64))
    phone: Mapped[str] = mapped_column(String(20))
    preferences: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class Product(Base):
    __tablename__ = "products"

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    title: Mapped[str] = mapped_column(String(128))
    category: Mapped[str] = mapped_column(String(32), index=True)
    description: Mapped[str] = mapped_column(Text, default="")
    # 当前商品价（申请价保时的"商品价"）与当前可享促销金额（单件）
    unit_price_cents: Mapped[int] = mapped_column(Integer)
    current_promo_cents: Mapped[int] = mapped_column(Integer, default=0)
    # 售后属性
    is_fresh: Mapped[bool] = mapped_column(Boolean, default=False)  # 生鲜易腐
    is_custom: Mapped[bool] = mapped_column(Boolean, default=False)  # 定制
    is_sealed: Mapped[bool] = mapped_column(Boolean, default=False)  # 已拆封密封/贴身/数字商品类，不支持无理由
    no_reason_excluded: Mapped[bool] = mapped_column(Boolean, default=False)  # 黄金/投资金银等非质量问题不支持无理由
    return_shipping_covered: Mapped[bool] = mapped_column(Boolean, default=False)  # 退货运费保障标识（卖家赠送的运费险类服务）
    # 价保属性
    price_protection_days: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 商品"N天价保"标识
    price_protection_excluded: Mapped[bool] = mapped_column(Boolean, default=False)  # 黄金等不支持价保
    stock: Mapped[int] = mapped_column(Integer, default=100)


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[str] = mapped_column(String(16), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[str] = mapped_column(String(24), index=True)
    # pending_payment / paid / shipped / delivered / cancelled / refunded
    channel: Mapped[str] = mapped_column(String(16), default="app")  # app=本店, third_party=非本店
    carrier: Mapped[str | None] = mapped_column(String(24), nullable=True)
    tracking_no: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    signed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    shipping_fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    promo_total_cents: Mapped[int] = mapped_column(Integer, default=0)  # 订单级促销总额（已分摊到行）
    red_packet_cents: Mapped[int] = mapped_column(Integer, default=0)  # 红包/积分抵扣（不参与分摊）
    paid_cents: Mapped[int] = mapped_column(Integer)  # 订单实付
    has_shipping_insurance: Mapped[bool] = mapped_column(Boolean, default=False)
    is_limited_time_deal: Mapped[bool] = mapped_column(Boolean, default=False)  # 秒杀/清仓/学生价/套装拆单
    address: Mapped[str] = mapped_column(String(256), default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)  # 仿真场景标签（用于评测）

    items: Mapped[list[OrderItem]] = relationship(
        back_populates="order", cascade="all, delete-orphan", lazy="selectin"
    )
    logistics_events: Mapped[list[LogisticsEvent]] = relationship(
        back_populates="order", cascade="all, delete-orphan", lazy="selectin"
    )


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id"))
    qty: Mapped[int] = mapped_column(Integer)
    unit_price_cents: Mapped[int] = mapped_column(Integer)  # 下单时商品单价（促销前）
    promo_alloc_cents: Mapped[int] = mapped_column(Integer, default=0)  # 该行分摊的促销金额
    after_promo_cents: Mapped[int] = mapped_column(Integer)  # 行级折后价 = 单价×数量 − 分摊

    order: Mapped[Order] = relationship(back_populates="items")
    product: Mapped[Product] = relationship(lazy="selectin")


class LogisticsEvent(Base):
    __tablename__ = "logistics_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    event_time: Mapped[datetime] = mapped_column(DateTime)
    code: Mapped[str] = mapped_column(String(32))
    # picked_up / in_transit / out_for_delivery / delivery_failed / signed / lost
    description: Mapped[str] = mapped_column(String(256), default="")

    order: Mapped[Order] = relationship(back_populates="logistics_events")


class Aftersale(Base):
    __tablename__ = "aftersales"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    order_id: Mapped[str | None] = mapped_column(ForeignKey("orders.id"), nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(String(16), nullable=True)
    type: Mapped[str] = mapped_column(String(24), index=True)
    # return / refund / exchange / reship / price_protection / courier_ticket / escalation
    status: Mapped[str] = mapped_column(String(24), index=True)
    # pending / processing / completed / pending_approval / rejected / closed
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(String(256), default="")
    idempotency_key: Mapped[str | None] = mapped_column(String(96), nullable=True, unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(String(96), primary_key=True)
    tool: Mapped[str] = mapped_column(String(64))
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime)


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime)
    actor: Mapped[str] = mapped_column(String(32), default="agent")
    tool: Mapped[str] = mapped_column(String(64))
    args: Mapped[dict] = mapped_column(JSON, default=dict)
    result: Mapped[dict] = mapped_column(JSON, default=dict)
    ok: Mapped[bool] = mapped_column(Boolean, default=True)


class PolicyDoc(Base):
    __tablename__ = "policy_docs"

    id: Mapped[str] = mapped_column(String(24), primary_key=True)
    title: Mapped[str] = mapped_column(String(128))
    category: Mapped[str] = mapped_column(String(32), default="全品类")
    doc_type: Mapped[str] = mapped_column(String(32), index=True)
    effective_date: Mapped[str] = mapped_column(String(16), default="2026-01-01")
    version: Mapped[str] = mapped_column(String(16), default="v1")
    content: Mapped[str] = mapped_column(Text)


class PolicyChunk(Base):
    __tablename__ = "policy_chunks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    doc_id: Mapped[str] = mapped_column(ForeignKey("policy_docs.id"), index=True)
    chunk_index: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(32), default="全品类", index=True)
    doc_type: Mapped[str] = mapped_column(String(32), default="")
    title: Mapped[str] = mapped_column(String(128), default="")


class ChunkEmbedding(Base):
    __tablename__ = "chunk_embeddings"

    chunk_id: Mapped[int] = mapped_column(ForeignKey("policy_chunks.id"), primary_key=True)
    model: Mapped[str] = mapped_column(String(64))
    dim: Mapped[int] = mapped_column(Integer)
    vector: Mapped[bytes] = mapped_column(LargeBinary)  # float32 little-endian


class Experience(Base):
    """Runtime experience store (RSI online): failure pattern -> successful fix."""

    __tablename__ = "experiences"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    code: Mapped[str] = mapped_column(String(64), index=True)
    tool: Mapped[str] = mapped_column(String(64), default="")
    context: Mapped[str] = mapped_column(String(512), default="")
    fix: Mapped[str] = mapped_column(String(512), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime)
    uses: Mapped[int] = mapped_column(Integer, default=0)
    effective: Mapped[int] = mapped_column(Integer, default=0)


class MemoryItem(Base):
    """Long-term memory: semantic facts/preferences and episodic ticket summaries."""

    __tablename__ = "memory_items"
    __table_args__ = (UniqueConstraint("user_id", "kind", "key", name="uq_memory_user_kind_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(16), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # semantic | episodic
    key: Mapped[str] = mapped_column(String(96))
    content: Mapped[str] = mapped_column(String(512))
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class MemoryVector(Base):
    """Vector layer of long-term memory: embedded historical dialogue snippets."""

    __tablename__ = "memory_vectors"
    __table_args__ = (UniqueConstraint("user_id", "kind", "key", name="uq_memory_vector_user_kind_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[str] = mapped_column(String(16), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="dialogue")  # dialogue
    key: Mapped[str] = mapped_column(String(96))
    content: Mapped[str] = mapped_column(String(1024))
    dim: Mapped[int] = mapped_column(Integer)
    vector: Mapped[bytes] = mapped_column(LargeBinary)  # float32 little-endian
    created_at: Mapped[datetime] = mapped_column(DateTime)
    updated_at: Mapped[datetime] = mapped_column(DateTime)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

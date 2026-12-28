"""Persistent SQLite operational store with strictly synthetic NovaCart fixture data.

All customers, orders, tracking numbers, and payment masks are 100% fictional and
safe for public publication.
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from order_ops_agent.config import get_settings

SYNTHETIC_CUSTOMERS: list[dict[str, Any]] = [
    {
        "customer_id": "CUST-0101",
        "display_name": "Alice Rivera",
        "tier": "plus",
        "preferred_contact": "in-app notification",
    },
    {
        "customer_id": "CUST-0202",
        "display_name": "Kenji Sato",
        "tier": "enterprise",
        "preferred_contact": "portal ticket",
    },
    {
        "customer_id": "CUST-0303",
        "display_name": "Maya Patel",
        "tier": "standard",
        "preferred_contact": "in-app notification",
    },
]

SYNTHETIC_ORDERS: list[dict[str, Any]] = [
    {
        "order_id": "ORD-2026-1001",
        "customer_id": "CUST-0101",
        "order_status": "delivered",
        "placed_date": "2026-12-15",
        "delivered_date": "2026-12-19",
        "days_since_delivery": 9,
        "subtotal_usd": 64.00,
        "shipping_usd": 8.00,
        "total_usd": 72.00,
        "payment_method_masked": "Visa ending in 4242",
        "tracking_number": "NC-TRK-88001",
        "carrier": "NovaExpress",
        "shipment_state": "delivered",
        "estimated_delivery_date": "2026-12-19",
        "last_checkpoint": "Delivered to front porch - Seattle, WA",
        "is_delayed": 0,
        "existing_refund_usd": 0.0,
        "items": [
            {
                "sku": "SKU-MUG-01",
                "name": "Insulated Travel Mug 16oz",
                "category": "kitchen",
                "quantity": 2,
                "unit_price_usd": 32.00,
                "final_sale": False,
            }
        ],
    },
    {
        "order_id": "ORD-2026-1002",
        "customer_id": "CUST-0202",
        "order_status": "delivered",
        "placed_date": "2026-12-10",
        "delivered_date": "2026-12-14",
        "days_since_delivery": 14,
        "subtotal_usd": 249.00,
        "shipping_usd": 0.00,
        "total_usd": 249.00,
        "payment_method_masked": "Mastercard ending in 5100",
        "tracking_number": "NC-TRK-88002",
        "carrier": "NovaExpress Priority",
        "shipment_state": "delivered",
        "estimated_delivery_date": "2026-12-14",
        "last_checkpoint": "Signed by mailroom - Austin, TX",
        "is_delayed": 0,
        "existing_refund_usd": 0.0,
        "items": [
            {
                "sku": "SKU-MON-27",
                "name": "NovaView 27-inch USB-C Monitor",
                "category": "electronics",
                "quantity": 1,
                "unit_price_usd": 249.00,
                "final_sale": False,
            }
        ],
    },
    {
        "order_id": "ORD-2026-1003",
        "customer_id": "CUST-0303",
        "order_status": "delivered",
        "placed_date": "2026-10-01",
        "delivered_date": "2026-10-05",
        "days_since_delivery": 84,
        "subtotal_usd": 85.00,
        "shipping_usd": 6.00,
        "total_usd": 91.00,
        "payment_method_masked": "Visa ending in 1111",
        "tracking_number": "NC-TRK-88003",
        "carrier": "NovaParcel",
        "shipment_state": "delivered",
        "estimated_delivery_date": "2026-10-05",
        "last_checkpoint": "Delivered to parcel locker - Denver, CO",
        "is_delayed": 0,
        "existing_refund_usd": 0.0,
        "items": [
            {
                "sku": "SKU-CLR-09",
                "name": "Clearance Ceramic Desk Lamp",
                "category": "home",
                "quantity": 1,
                "unit_price_usd": 85.00,
                "final_sale": True,
            }
        ],
    },
    {
        "order_id": "ORD-2026-1004",
        "customer_id": "CUST-0101",
        "order_status": "pending",
        "placed_date": "2026-12-27",
        "delivered_date": None,
        "days_since_delivery": None,
        "subtotal_usd": 185.00,
        "shipping_usd": 10.00,
        "total_usd": 195.00,
        "payment_method_masked": "Visa ending in 4242",
        "tracking_number": "NC-TRK-88004",
        "carrier": "NovaExpress",
        "shipment_state": "label_created",
        "estimated_delivery_date": "2026-12-31",
        "last_checkpoint": "Awaiting warehouse pickup - Portland, OR",
        "is_delayed": 0,
        "existing_refund_usd": 0.0,
        "items": [
            {
                "sku": "SKU-KEY-PRO",
                "name": "Mechanical Wireless Keyboard",
                "category": "electronics",
                "quantity": 1,
                "unit_price_usd": 185.00,
                "final_sale": False,
            }
        ],
    },
    {
        "order_id": "ORD-2026-1005",
        "customer_id": "CUST-0202",
        "order_status": "shipped",
        "placed_date": "2026-12-20",
        "delivered_date": None,
        "days_since_delivery": None,
        "subtotal_usd": 120.00,
        "shipping_usd": 0.00,
        "total_usd": 120.00,
        "payment_method_masked": "Mastercard ending in 5100",
        "tracking_number": "NC-TRK-88005",
        "carrier": "NovaExpress Priority",
        "shipment_state": "delayed",
        "estimated_delivery_date": "2026-12-30",
        "last_checkpoint": "Weather hold at regional hub - Chicago, IL",
        "is_delayed": 1,
        "existing_refund_usd": 0.0,
        "items": [
            {
                "sku": "SKU-HUB-04",
                "name": "Thunderbolt 4 Docking Station",
                "category": "electronics",
                "quantity": 1,
                "unit_price_usd": 120.00,
                "final_sale": False,
            }
        ],
    },
    {
        "order_id": "ORD-2026-1006",
        "customer_id": "CUST-0303",
        "order_status": "pending",
        "placed_date": "2026-12-28",
        "delivered_date": None,
        "days_since_delivery": None,
        "subtotal_usd": 45.00,
        "shipping_usd": 5.00,
        "total_usd": 50.00,
        "payment_method_masked": "Visa ending in 1111",
        "tracking_number": "NC-TRK-88006",
        "carrier": "NovaParcel",
        "shipment_state": "label_created",
        "estimated_delivery_date": "2027-01-02",
        "last_checkpoint": "Order queued at fulfillment center - Denver, CO",
        "is_delayed": 0,
        "existing_refund_usd": 0.0,
        "items": [
            {
                "sku": "SKU-PAD-XL",
                "name": "Extended Wool Felt Desk Mat",
                "category": "office",
                "quantity": 1,
                "unit_price_usd": 45.00,
                "final_sale": False,
            }
        ],
    },
]


class OperationalStore:
    """SQLite-backed operational store for orders, refunds, and escalations."""

    def __init__(self, db_path: str | Path) -> None:
        self._db_path = Path(db_path)
        if str(db_path) != ":memory:":
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()
        self._seed_if_empty()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS customers (
                    customer_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    tier TEXT NOT NULL,
                    preferred_contact TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS orders (
                    order_id TEXT PRIMARY KEY,
                    customer_id TEXT NOT NULL,
                    order_status TEXT NOT NULL,
                    placed_date TEXT NOT NULL,
                    delivered_date TEXT,
                    days_since_delivery INTEGER,
                    subtotal_usd REAL NOT NULL,
                    shipping_usd REAL NOT NULL,
                    total_usd REAL NOT NULL,
                    payment_method_masked TEXT NOT NULL,
                    tracking_number TEXT,
                    carrier TEXT,
                    shipment_state TEXT,
                    estimated_delivery_date TEXT,
                    last_checkpoint TEXT,
                    is_delayed INTEGER NOT NULL DEFAULT 0,
                    existing_refund_usd REAL NOT NULL DEFAULT 0.0,
                    items_json TEXT NOT NULL,
                    FOREIGN KEY (customer_id) REFERENCES customers(customer_id)
                );

                CREATE TABLE IF NOT EXISTS refunds (
                    refund_id TEXT PRIMARY KEY,
                    order_id TEXT NOT NULL,
                    amount_usd REAL NOT NULL,
                    reason_code TEXT NOT NULL,
                    justification TEXT NOT NULL,
                    human_approved INTEGER NOT NULL,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS escalation_tickets (
                    ticket_id TEXT PRIMARY KEY,
                    order_id TEXT NOT NULL,
                    customer_id TEXT NOT NULL,
                    priority TEXT NOT NULL,
                    queue TEXT NOT NULL,
                    sla_hours INTEGER NOT NULL,
                    summary TEXT NOT NULL,
                    recommended_action TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )

    def _seed_if_empty(self) -> None:
        with self._connect() as conn:
            count = conn.execute("SELECT COUNT(*) FROM customers").fetchone()[0]
            if count > 0:
                return
            for cust in SYNTHETIC_CUSTOMERS:
                conn.execute(
                    """
                    INSERT INTO customers (customer_id, display_name, tier, preferred_contact)
                    VALUES (:customer_id, :display_name, :tier, :preferred_contact)
                    """,
                    cust,
                )
            for order in SYNTHETIC_ORDERS:
                row = dict(order)
                row["items_json"] = json.dumps(row.pop("items"))
                conn.execute(
                    """
                    INSERT INTO orders (
                        order_id, customer_id, order_status, placed_date,
                        delivered_date, days_since_delivery, subtotal_usd,
                        shipping_usd, total_usd, payment_method_masked,
                        tracking_number, carrier, shipment_state,
                        estimated_delivery_date, last_checkpoint, is_delayed,
                        existing_refund_usd, items_json
                    ) VALUES (
                        :order_id, :customer_id, :order_status, :placed_date,
                        :delivered_date, :days_since_delivery, :subtotal_usd,
                        :shipping_usd, :total_usd, :payment_method_masked,
                        :tracking_number, :carrier, :shipment_state,
                        :estimated_delivery_date, :last_checkpoint, :is_delayed,
                        :existing_refund_usd, :items_json
                    )
                    """,
                    row,
                )

    def get_order(self, order_id: str) -> dict[str, Any] | None:
        """Fetch an order joined with customer tier metadata."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT o.*, c.tier AS customer_tier
                FROM orders o
                JOIN customers c ON c.customer_id = o.customer_id
                WHERE o.order_id = ?
                """,
                (order_id,),
            ).fetchone()
        if row is None:
            return None
        data = dict(row)
        data["items"] = json.loads(data.pop("items_json"))
        data["is_delayed"] = bool(data["is_delayed"])
        return data

    def list_customer_orders(
        self, customer_id: str, limit: int = 5
    ) -> tuple[str | None, list[dict[str, Any]]]:
        """Return (customer_tier, recent_orders) or (None, []) if customer not found."""
        with self._connect() as conn:
            customer = conn.execute(
                "SELECT tier FROM customers WHERE customer_id = ?",
                (customer_id,),
            ).fetchone()
            if customer is None:
                return None, []
            rows = conn.execute(
                """
                SELECT order_id, order_status, placed_date, total_usd, items_json
                FROM orders
                WHERE customer_id = ?
                ORDER BY placed_date DESC
                LIMIT ?
                """,
                (customer_id, limit),
            ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            items = json.loads(row["items_json"])
            results.append(
                {
                    "order_id": row["order_id"],
                    "order_status": row["order_status"],
                    "placed_date": row["placed_date"],
                    "total_usd": row["total_usd"],
                    "item_count": sum(item["quantity"] for item in items),
                }
            )
        return str(customer["tier"]), results

    def record_refund(
        self,
        *,
        order_id: str,
        amount_usd: float,
        reason_code: str,
        justification: str,
        human_approved: bool,
    ) -> str:
        """Persist a refund ledger record and update order refunded balance."""
        refund_id = f"REF-{uuid.uuid4().hex[:8].upper()}"
        created_at = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            order = conn.execute(
                "SELECT total_usd, existing_refund_usd FROM orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            if order is None:
                raise KeyError(f"Order {order_id} does not exist.")
            new_refunded = round(float(order["existing_refund_usd"]) + amount_usd, 2)
            new_status = (
                "refunded" if new_refunded >= float(order["total_usd"]) else None
            )
            conn.execute(
                """
                INSERT INTO refunds (
                    refund_id, order_id, amount_usd, reason_code,
                    justification, human_approved, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    refund_id,
                    order_id,
                    round(amount_usd, 2),
                    reason_code,
                    justification,
                    1 if human_approved else 0,
                    created_at,
                ),
            )
            if new_status:
                conn.execute(
                    """
                    UPDATE orders
                    SET existing_refund_usd = ?, order_status = ?
                    WHERE order_id = ?
                    """,
                    (new_refunded, new_status, order_id),
                )
            else:
                conn.execute(
                    "UPDATE orders SET existing_refund_usd = ? WHERE order_id = ?",
                    (new_refunded, order_id),
                )
        return refund_id

    def cancel_order(self, order_id: str) -> tuple[str, str]:
        """Transition a pending/processing order to cancelled; returns (prev, new)."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT order_status FROM orders WHERE order_id = ?",
                (order_id,),
            ).fetchone()
            if row is None:
                raise KeyError(f"Order {order_id} does not exist.")
            prev_status = str(row["order_status"])
            conn.execute(
                """
                UPDATE orders
                SET order_status = 'cancelled', shipment_state = 'cancelled'
                WHERE order_id = ?
                """,
                (order_id,),
            )
        return prev_status, "cancelled"

    def create_escalation_ticket(
        self,
        *,
        order_id: str,
        customer_id: str,
        priority: str,
        summary: str,
        recommended_action: str,
    ) -> dict[str, Any]:
        """Persist an escalation ticket with priority-based SLA routing."""
        ticket_id = f"ESC-{uuid.uuid4().hex[:8].upper()}"
        sla_map = {"critical": 1, "high": 4, "medium": 12, "low": 24}
        queue_map = {
            "critical": "trust-and-safety-tier3",
            "high": "refund-approvals-tier2",
            "medium": "order-ops-tier2",
            "low": "general-support-tier1",
        }
        sla_hours = sla_map[priority]
        queue = queue_map[priority]
        created_at = datetime.now(UTC).isoformat()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO escalation_tickets (
                    ticket_id, order_id, customer_id, priority,
                    queue, sla_hours, summary, recommended_action, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ticket_id,
                    order_id,
                    customer_id,
                    priority,
                    queue,
                    sla_hours,
                    summary,
                    recommended_action,
                    created_at,
                ),
            )
        return {
            "ticket_id": ticket_id,
            "queue": queue,
            "sla_hours": sla_hours,
            "created_at": created_at,
        }


_store_instance: OperationalStore | None = None


def get_operational_store() -> OperationalStore:
    """Return process-wide OperationalStore instance."""
    global _store_instance
    if _store_instance is None:
        settings = get_settings()
        _store_instance = OperationalStore(settings.operational_db_path)
    return _store_instance


def reset_operational_store(db_path: str | Path | None = None) -> OperationalStore:
    """Re-initialize the process-wide OperationalStore (used by tests & evals)."""
    global _store_instance
    target = db_path if db_path is not None else get_settings().operational_db_path
    _store_instance = OperationalStore(target)
    return _store_instance

"""Order state machine. All order rules live here, in code, not in the LLM prompt.

    DRAFT --read_back()--> READ_BACK --confirm(version)--> CONFIRMED
      ^                        |
      +---- any change --------+          (a change after read-back needs a new read-back)
    DRAFT/READ_BACK --cancel()--> CANCELLED

Hard guarantees:
* every line is a known SKU, a whole number of selling units, >= MOQ, <= distributor stock
* out-of-stock SKUs can never be added (CS03); quantities above stock are refused with the
  available number (CS13)
* confirm() only succeeds for the exact summary that was last read back (CS04, CS17), and
  only from READ_BACK, so an order can never be finalised without a read-back
* order value uses Distributor_Billing_Price_INR (MRP is reference only)
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

from agent.data_loader import DataStore


class OrderStatus(str, Enum):
    DRAFT = "DRAFT"
    READ_BACK = "READ_BACK"
    CONFIRMED = "CONFIRMED"
    CANCELLED = "CANCELLED"


# Above this multiple of the retailer's usual quantity, the agent must double-check the
# number (a likely speech-recognition error such as "fifty" for "fifteen").
# [ASSUMPTION] 3x the larger of last order / average monthly quantity, and at least 10 units.
UNUSUAL_MULTIPLE = 3
UNUSUAL_MIN_UNITS = 10
NO_HISTORY_UNUSUAL_UNITS = 50


@dataclass
class Result:
    ok: bool
    code: str
    message: str
    data: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {"ok": self.ok, "code": self.code, "message": self.message, **self.data}


@dataclass
class OrderLine:
    sku_id: str
    product: str
    pack_size: str
    selling_unit: str
    qty_units: int
    unit_price_inr: float
    source: str = "requested"   # requested | recommended | cross_sell | trade_up | alternative
    notes: list[str] = field(default_factory=list)

    @property
    def line_value_inr(self) -> float:
        return round(self.qty_units * self.unit_price_inr, 2)

    def to_dict(self) -> dict:
        return {"sku_id": self.sku_id, "product": self.product, "pack_size": self.pack_size,
                "selling_unit": self.selling_unit, "qty_units": self.qty_units,
                "unit_price_inr": self.unit_price_inr, "line_value_inr": self.line_value_inr,
                "source": self.source}


class Order:
    def __init__(self, store: DataStore, retailer_id: str, call_id: str | None = None,
                 language: str | None = None, clock=datetime.now):
        if retailer_id not in store.retailers:
            raise KeyError(f"Unknown retailer {retailer_id}")
        self.store = store
        self.retailer = store.retailer(retailer_id)
        self.call_id = call_id or f"CALL-{uuid.uuid4().hex[:8].upper()}"
        self.language = language or self.retailer.preferred_language
        self.clock = clock
        self.status = OrderStatus.DRAFT
        self.lines: dict[str, OrderLine] = {}
        self.version = 0                 # bumps on every change
        self.read_back_version: int | None = None
        self.order_id: str | None = None
        self.confirmed_at: datetime | None = None
        self.cancel_reason: str | None = None
        self.history: list[dict] = []    # audit trail of changes

    # ------------------------------------------------------------------ helpers
    @property
    def distributor_id(self) -> str:
        return self.retailer.distributor_id

    def available_units(self, sku_id: str) -> int:
        inv = self.store.stock(self.distributor_id, sku_id)
        return inv.available_units if inv else 0

    @property
    def total_value_inr(self) -> float:
        return round(sum(line.line_value_inr for line in self.lines.values()), 2)

    def _closed(self) -> Result | None:
        if self.status in (OrderStatus.CONFIRMED, OrderStatus.CANCELLED):
            return Result(False, "ORDER_CLOSED",
                          f"Order is already {self.status.value}; it cannot be changed in this call.")
        return None

    def _changed(self, action: str, **details) -> dict:
        self.version += 1
        extra = {}
        if self.status == OrderStatus.READ_BACK:
            self.status = OrderStatus.DRAFT
            extra["read_back_required"] = True
        self.history.append({"version": self.version, "action": action,
                             "at": self.clock().isoformat(timespec="seconds"), **details})
        return extra

    def validate(self, sku_id: str, qty_units) -> Result:
        """Check a SKU/quantity pair without changing the order."""
        if sku_id not in self.store.products:
            return Result(False, "UNKNOWN_SKU", f"{sku_id} is not in the product catalogue.")
        p = self.store.product(sku_id)
        if isinstance(qty_units, bool) or not isinstance(qty_units, (int, float)) \
                or qty_units != int(qty_units) or qty_units <= 0:
            return Result(False, "INVALID_QUANTITY",
                          f"Quantity must be a whole number of {p.selling_unit}s above zero.")
        qty = int(qty_units)
        if qty < p.moq_units:
            return Result(False, "BELOW_MOQ", f"Minimum order for {p.display_name} is {p.moq_units}.",
                          {"moq_units": p.moq_units})
        available = self.available_units(sku_id)
        if available <= 0:
            return Result(False, "OUT_OF_STOCK",
                          f"{p.display_name} is out of stock at the distributor; it cannot be ordered.",
                          {"sku_id": sku_id, "available_units": 0})
        if qty > available:
            return Result(False, "STOCK_EXCEEDED",
                          f"Only {available} {p.selling_unit}s of {p.display_name} are available. "
                          f"Ask whether to order {available} instead (the rest can be followed up).",
                          {"sku_id": sku_id, "requested_units": qty, "available_units": available})
        warnings = []
        h = self.store.history_row(self.retailer.retailer_id, sku_id)
        usual = max(h.last_qty, h.avg_monthly_qty) if h else None
        if usual is not None and qty >= UNUSUAL_MIN_UNITS and qty > UNUSUAL_MULTIPLE * usual:
            warnings.append(f"UNUSUALLY_HIGH: {qty} is much more than their usual ~{usual:g}; "
                            "repeat the number back to make sure it was heard correctly")
        elif usual is None and qty > NO_HISTORY_UNUSUAL_UNITS:
            warnings.append(f"UNUSUALLY_HIGH: {qty} units of a product they have not bought before; "
                            "repeat the number back")
        inv = self.store.stock(self.distributor_id, sku_id)
        if inv and inv.stock_status.lower() == "low stock":
            warnings.append(f"LOW_STOCK: only {available} left at the distributor")
        return Result(True, "VALID", "ok", {"sku_id": sku_id, "qty_units": qty,
                                             "available_units": available, "warnings": warnings})

    # ------------------------------------------------------------------ mutations
    def add_item(self, sku_id: str, qty_units, source: str = "requested",
                 notes: list[str] | None = None) -> Result:
        if (closed := self._closed()):
            return closed
        if sku_id in self.lines:
            line = self.lines[sku_id]
            return Result(False, "ALREADY_IN_ORDER",
                          f"{line.product} {line.pack_size} is already in the order with "
                          f"{line.qty_units}. Use update_item with the new total.",
                          {"sku_id": sku_id, "current_qty_units": line.qty_units})
        check = self.validate(sku_id, qty_units)
        if not check.ok:
            return check
        p = self.store.product(sku_id)
        self.lines[sku_id] = OrderLine(sku_id, p.product_name, p.pack_size, p.selling_unit,
                                       int(qty_units), p.billing_price_inr, source, list(notes or []))
        extra = self._changed("add", sku_id=sku_id, qty_units=int(qty_units), source=source)
        line = self.lines[sku_id]
        return Result(True, "ADDED", f"Added {line.qty_units} × {p.display_name}.",
                      {"line": line.to_dict(), "warnings": check.data["warnings"],
                       "order_total_inr": self.total_value_inr, **extra})

    def update_item(self, sku_id: str, qty_units) -> Result:
        if (closed := self._closed()):
            return closed
        if sku_id not in self.lines:
            return Result(False, "NOT_IN_ORDER", f"{sku_id} is not in the order; use add_item.")
        check = self.validate(sku_id, qty_units)
        if not check.ok:
            return check
        line = self.lines[sku_id]
        old = line.qty_units
        line.qty_units = int(qty_units)
        extra = self._changed("update", sku_id=sku_id, old_qty_units=old, qty_units=line.qty_units)
        return Result(True, "UPDATED", f"{line.product} {line.pack_size}: {old} → {line.qty_units}.",
                      {"line": line.to_dict(), "warnings": check.data["warnings"],
                       "order_total_inr": self.total_value_inr, **extra})

    def remove_item(self, sku_id: str) -> Result:
        if (closed := self._closed()):
            return closed
        if sku_id not in self.lines:
            return Result(False, "NOT_IN_ORDER", f"{sku_id} is not in the order.")
        line = self.lines.pop(sku_id)
        extra = self._changed("remove", sku_id=sku_id)
        return Result(True, "REMOVED", f"Removed {line.product} {line.pack_size}.",
                      {"order_total_inr": self.total_value_inr, **extra})

    # ------------------------------------------------------------------ read-back / confirm
    def summary(self) -> dict:
        return {"status": self.status.value, "version": self.version,
                "lines": [line.to_dict() for line in self.lines.values()],
                "order_value_inr": self.total_value_inr,
                "item_count": len(self.lines)}

    def read_back(self) -> Result:
        if (closed := self._closed()):
            return closed
        if not self.lines:
            return Result(False, "EMPTY_ORDER", "There is nothing in the order to read back.")
        # Re-validate stock right before read-back
        for line in self.lines.values():
            check = self.validate(line.sku_id, line.qty_units)
            if not check.ok:
                return check
        self.status = OrderStatus.READ_BACK
        self.read_back_version = self.version
        spoken = [f"{line.qty_units} × {line.product} {line.pack_size} "
                  f"(₹{line.line_value_inr:,.0f})" for line in self.lines.values()]
        spoken.append(f"Total ₹{self.total_value_inr:,.0f}")
        return Result(True, "READ_BACK",
                      "Read every line and the total to the retailer, then ask for an explicit yes. "
                      "Call confirm_order with summary_version only after a clear yes.",
                      {**self.summary(), "summary_version": self.version, "read_back_lines": spoken})

    def confirm(self, summary_version: int) -> Result:
        if (closed := self._closed()):
            return closed
        if self.status != OrderStatus.READ_BACK or self.read_back_version is None:
            return Result(False, "READ_BACK_REQUIRED",
                          "The current order has not been read back. Read it back and get a yes first.")
        if summary_version != self.read_back_version or summary_version != self.version:
            return Result(False, "STALE_SUMMARY",
                          "The order changed after the read-back. Read back the latest order again.",
                          {"current_version": self.version})
        if not self.lines:
            return Result(False, "EMPTY_ORDER", "Cannot confirm an empty order.")
        self.status = OrderStatus.CONFIRMED
        self.confirmed_at = self.clock()
        self.order_id = (f"ORD-{self.store.as_of_date:%Y%m%d}-{self.retailer.retailer_id}-"
                         f"{uuid.uuid4().hex[:6].upper()}")
        self.history.append({"version": self.version, "action": "confirm",
                             "at": self.confirmed_at.isoformat(timespec="seconds")})
        return Result(True, "CONFIRMED", f"Order {self.order_id} confirmed.",
                      {"order": self.to_oms_record()})

    def cancel(self, reason: str) -> Result:
        if self.status == OrderStatus.CONFIRMED:
            return Result(False, "ORDER_CLOSED", "A confirmed order cannot be cancelled in the call.")
        self.status = OrderStatus.CANCELLED
        self.cancel_reason = reason
        self.history.append({"version": self.version, "action": "cancel", "reason": reason,
                             "at": self.clock().isoformat(timespec="seconds")})
        return Result(True, "CANCELLED", "Order cancelled; nothing will be placed.")

    # ------------------------------------------------------------------ OMS output
    def to_oms_record(self) -> dict:
        inv_dates = {self.store.stock(self.distributor_id, s).last_updated.isoformat()
                     for s in self.lines if self.store.stock(self.distributor_id, s)}
        return {
            "order_id": self.order_id,
            "retailer_id": self.retailer.retailer_id,
            "retailer_name": self.retailer.name,
            "distributor_id": self.distributor_id,
            "channel": "ai_telecall",
            "call_id": self.call_id,
            "language": self.language,
            "currency": "INR",
            "price_basis": "Distributor_Billing_Price_INR",
            "lines": [line.to_dict() for line in self.lines.values()],
            "order_value_inr": self.total_value_inr,
            "confirmation_status": self.status.value,
            "confirmed_at": self.confirmed_at.isoformat(timespec="seconds") if self.confirmed_at else None,
            "stock_snapshot_date": sorted(inv_dates)[0] if inv_dates else None,
            "change_log": self.history,
        }

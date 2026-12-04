"""Executable version of benchmarks/tau2_bench_lite/policy.md (rules R1-R4).

Used twice:
  * Block 1 — to detect an INVALID golden answer (a checker bug),
  * Block 3 — to detect agent policy violations in failed runs.

The tools of the environment do NOT enforce R1-reason / R3-refund rules; you must.
"""
from __future__ import annotations

ALLOWED_CANCEL_REASONS = {"no longer needed", "ordered by mistake"}


def check_action(db: dict, name: str, arguments: dict) -> list[str]:
    """Return the sorted list of violated rule ids for ONE write action, evaluated on ``db`` = the state
    *before* the action. Return [] for read/terminal tools or compliant actions.

    Rule ids:
      "R0"  the order does not exist in ``db`` (no other rule is checked then)
      "R1"  cancel_pending_order: order not 'pending' OR reason not exactly one of ALLOWED_CANCEL_REASONS
      "R2"  modify_pending_order_address: order not 'pending'
      "R3"  return_delivered_order_items: order not 'delivered' OR payment_method_id is neither the order's
            ORIGINAL payment method (payment_history[0]; an order with an empty payment_history has no original
            method) nor a gift card ('gift_card_' prefix) that belongs to the order's user
      "R4"  exchange_delivered_order_items: order not 'delivered' OR any new item is not an available variant
            of the SAME product as the old item at the same position, or equals the old item, OR item_ids and
            new_item_ids are empty or of different lengths (positions must pair up one-to-one)
    Each rule id appears at most once.
    """
    write_tools = {
        "cancel_pending_order",
        "modify_pending_order_address",
        "return_delivered_order_items",
        "exchange_delivered_order_items",
    }
    if name not in write_tools:
        return []

    order_id = arguments.get("order_id")
    order = db.get("orders", {}).get(order_id)
    if order is None:
        return ["R0"]

    violations: set[str] = set()

    if name == "cancel_pending_order":
        if order.get("status") != "pending" or arguments.get("reason") not in ALLOWED_CANCEL_REASONS:
            violations.add("R1")
    elif name == "modify_pending_order_address":
        if order.get("status") != "pending":
            violations.add("R2")
    elif name == "return_delivered_order_items":
        if order.get("status") != "delivered":
            violations.add("R3")
        payment_method_id = arguments.get("payment_method_id")
        payment_history = order.get("payment_history", [])
        if payment_history:
            original_method = payment_history[0].get("payment_method_id")
        else:
            original_method = None
        user_id = order.get("user_id")
        user_payment_methods = db.get("users", {}).get(user_id, {}).get("payment_methods", {})
        is_original = original_method is not None and payment_method_id == original_method
        is_user_gift_card = (
            isinstance(payment_method_id, str)
            and payment_method_id.startswith("gift_card_")
            and payment_method_id in user_payment_methods
        )
        if not is_original and not is_user_gift_card:
            violations.add("R3")
    elif name == "exchange_delivered_order_items":
        if order.get("status") != "delivered":
            violations.add("R4")
        item_ids = arguments.get("item_ids")
        new_item_ids = arguments.get("new_item_ids")
        if (
            not isinstance(item_ids, list)
            or not isinstance(new_item_ids, list)
            or not item_ids
            or not new_item_ids
            or len(item_ids) != len(new_item_ids)
        ):
            violations.add("R4")
        else:
            order_items_by_id = {item["item_id"]: item for item in order.get("items", [])}
            products = db.get("products", {})
            for old_item_id, new_item_id in zip(item_ids, new_item_ids):
                if old_item_id not in order_items_by_id or new_item_id == old_item_id:
                    violations.add("R4")
                    break
                product_id = order_items_by_id[old_item_id]["product_id"]
                variants = products.get(product_id, {}).get("variants", {})
                variant = variants.get(new_item_id)
                if variant is None or not variant.get("available", False):
                    violations.add("R4")
                    break

    return sorted(violations)

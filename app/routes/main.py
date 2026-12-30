import hmac
import os
import re
import secrets
import uuid
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation
from urllib.parse import quote, urlsplit

import httpx
import requests
from flask import (
    Blueprint,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from postgrest.exceptions import APIError
from supabase import create_client

from app.order_status import ORDER_STATUS_BADGES, ORDER_STATUS_TRANSITIONS
from app.order_amounts import order_amounts, won_amount
from app.routes.auth import (
    admin_required,
    get_authenticated_supabase_client,
    login_required,
)
from app.supabase_clients import get_trusted_supabase_client as _trusted_supabase_client

main = Blueprint("main", __name__)


def _public_supabase_client():
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_key = os.getenv("SUPABASE_PUBLISHABLE_KEY")
    if not supabase_url or not supabase_key:
        raise RuntimeError("Supabase 상품 조회 환경 변수가 설정되지 않았습니다.")
    return create_client(supabase_url, supabase_key)


def _toss_payment_keys():
    client_key = os.getenv("TOSSPAYMENTS_CLIENT_KEY")
    secret_key = os.getenv("TOSSPAYMENTS_SECRET_KEY")
    if client_key or secret_key:
        return client_key, secret_key
    return (
        os.getenv("TOSS_CLIENT_KEY"),
        os.getenv("TOSS_SECRET_KEY"),
    )


def _toss_payment_enabled():
    client_key, secret_key = _toss_payment_keys()
    return bool(
        client_key
        and client_key.startswith("test_ck_")
        and secret_key
        and secret_key.startswith("test_sk_")
    )


def _render_payment_page(order, items, payment_error=None, status=200):
    amount = int(won_amount(order["total_amount"]))
    if amount <= 0:
        return render_template(
            "product_error.html",
            message="무료 주문은 지원하지 않습니다." if amount == 0 else "결제 금액을 확인할 수 없습니다.",
        ), 409
    item_names = [item["product_name"] for item in items]
    order_name = ", ".join(item_names[:2])
    if len(item_names) > 2:
        order_name += f" 외 {len(item_names) - 2}건"
    if len(order_name) > 100:
        order_name = order_name[:97] + "..."

    site_url = os.getenv("SITE_URL", "").strip()
    if not site_url:
        origin = urlsplit(request.host_url)
        if (
            origin.scheme not in {"http", "https"}
            or origin.hostname not in {"localhost", "127.0.0.1", "::1"}
            or origin.username is not None
            or origin.password is not None
        ):
            return render_template(
                "product_error.html",
                message="결제 리디렉션 주소가 설정되지 않았습니다. 관리자에게 문의해 주세요.",
            ), 503
        site_url = request.host_url
    site_url = site_url.rstrip("/")
    return (
        render_template(
            "payment.html",
            order=order,
            items=items,
            order_name=order_name,
            amount=amount,
            client_key=_toss_payment_keys()[0],
            customer_key=uuid.uuid4().hex,
            success_url=f"{site_url}{url_for('main.toss_payment_success')}",
            fail_url=(
                f"{site_url}{url_for('main.toss_payment_fail')}"
                f"?order_id={quote(order['order_number'], safe='')}"
            ),
            payment_error=payment_error,
        ),
        status,
    )


def _approve_toss_payment(payment_key, order_id, amount, secret_key):
    auth = (secret_key, "")
    response = requests.post(
        "https://api.tosspayments.com/v1/payments/confirm",
        auth=auth,
        headers={"Idempotency-Key": f"confirm-{order_id}"},
        json={"paymentKey": payment_key, "orderId": order_id, "amount": amount},
        timeout=10,
    )
    try:
        payment = response.json()
    except ValueError:
        response.raise_for_status()
        raise ValueError("토스 결제 승인 응답이 올바르지 않습니다.") from None
    if not isinstance(payment, dict):
        raise ValueError("토스 결제 승인 응답이 올바르지 않습니다.")

    if payment.get("code") == "ALREADY_PROCESSED_PAYMENT":
        payment = _get_toss_payment(payment_key, secret_key)
    else:
        response.raise_for_status()
    return payment


def _get_toss_payment(payment_key, secret_key):
    response = requests.get(
        "https://api.tosspayments.com/v1/payments/" + quote(payment_key, safe=""),
        auth=(secret_key, ""),
        timeout=10,
    )
    response.raise_for_status()
    try:
        payment = response.json()
    except ValueError:
        raise ValueError("토스 결제 조회 응답이 올바르지 않습니다.") from None
    if not isinstance(payment, dict):
        raise ValueError("토스 결제 조회 응답이 올바르지 않습니다.")
    return payment


def _get_toss_payment_by_order_id(order_number, secret_key):
    response = requests.get(
        "https://api.tosspayments.com/v1/payments/orders/"
        + quote(order_number, safe=""),
        auth=(secret_key, ""),
        timeout=10,
    )
    if response.status_code == 404:
        error = response.json()
        if isinstance(error, dict) and error.get("code") == "NOT_FOUND_PAYMENT":
            return None
    response.raise_for_status()
    try:
        payment = response.json()
    except ValueError:
        raise ValueError("토스 결제 조회 응답이 올바르지 않습니다.") from None
    if not isinstance(payment, dict):
        raise ValueError("토스 결제 조회 응답이 올바르지 않습니다.")
    return payment


def _cancel_toss_payment(payment_key, order_number, secret_key):
    response = requests.post(
        "https://api.tosspayments.com/v1/payments/"
        + quote(payment_key, safe="")
        + "/cancel",
        auth=(secret_key, ""),
        headers={"Idempotency-Key": f"cancel-{order_number}"},
        json={"cancelReason": "주문 취소 요청"},
        timeout=10,
    )
    response.raise_for_status()
    try:
        payment = response.json()
    except ValueError:
        raise ValueError("토스 결제 취소 응답이 올바르지 않습니다.") from None
    if not isinstance(payment, dict):
        raise ValueError("토스 결제 취소 응답이 올바르지 않습니다.")
    return payment


def _matches_toss_payment(payment, order, expected_amount):
    try:
        return (
            payment.get("paymentKey") == order["payment_key"]
            and payment.get("orderId") == order["order_number"]
            and payment.get("currency") == "KRW"
            and won_amount(payment.get("totalAmount")) == expected_amount
        )
    except ValueError:
        return False


def _is_full_cancellation(payment, expected_amount):
    cancels = payment.get("cancels")
    if (
        payment.get("status") != "CANCELED"
        or not isinstance(cancels, list)
        or len(cancels) != 1
        or not isinstance(cancels[0], dict)
        or cancels[0].get("cancelStatus") != "DONE"
    ):
        return False
    try:
        return (
            won_amount(payment.get("balanceAmount")) == 0
            and won_amount(cancels[0].get("cancelAmount")) == expected_amount
        )
    except ValueError:
        return False


def _format_price(price):
    return "{:,}원".format(price)


def _unit_price(product, option):
    base_price = (
        product["price"] if product["sale_price"] is None else product["sale_price"]
    )
    return base_price + (option.get("additional_price") or 0)


def _validate_order_items_current(client, items):
    subtotal = 0
    stock_requirements = {}
    for item in items:
        quantity = item["quantity"]
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            return None, "주문 수량을 확인할 수 없습니다."

        product_response = (
            client.table("products")
            .select("price, sale_price")
            .eq("id", item["product_id"])
            .limit(1)
            .execute()
        )
        option_response = (
            client.table("product_options")
            .select("id, product_id, stock, additional_price")
            .eq("id", item["option_id"])
            .eq("product_id", item["product_id"])
            .limit(1)
            .execute()
        )
        if not product_response.data or not option_response.data:
            return None, "주문 상품 또는 옵션을 확인할 수 없습니다."

        product = product_response.data[0]
        option = option_response.data[0]
        unit_price = _unit_price(product, option)
        if item["price"] != unit_price:
            return None, "상품 가격이 변경되었습니다. 장바구니에서 다시 주문해 주세요."
        stock_requirements.setdefault(
            option["id"], {"stock": option["stock"], "quantity": 0}
        )
        stock_requirements[option["id"]]["quantity"] += quantity
        subtotal += unit_price * quantity

    for requirement in stock_requirements.values():
        if requirement["quantity"] > requirement["stock"]:
            return None, f"재고가 부족합니다(현재 {requirement['stock']}개)"
    return subtotal, None


def _product_for_display(product):
    sale_price = product.get("sale_price")
    selling_price = product["price"] if sale_price is None else sale_price
    return {
        **product,
        "price_display": _format_price(product["price"]),
        "sale_price_display": _format_price(selling_price),
        "has_discount": sale_price is not None,
    }


def _checkout_cart_data(client, profile_id):
    response = (
        client.table("carts")
        .select(
            "id, product_id, option_id, quantity, "
            "products!carts_product_id_fkey(name, thumbnail_url, price, sale_price), "
            "product_options!cart_option_product_fk(color, size, stock, additional_price)"
        )
        .eq("profile_id", profile_id)
        .order("created_at", desc=True)
        .execute()
    )
    if not response.data:
        return None

    items = []
    subtotal = 0
    for item in response.data:
        product = item["products"]
        option = item["product_options"]
        unit_price = _unit_price(product, option)
        line_total = unit_price * item["quantity"]
        subtotal += line_total
        items.append(
            {
                "product_id": item["product_id"],
                "cart_id": item["id"],
                "option_id": item["option_id"],
                "product_name": product["name"],
                "thumbnail_url": product["thumbnail_url"],
                "color": option["color"],
                "size": option["size"],
                "stock": option["stock"],
                "quantity": item["quantity"],
                "unit_price": unit_price,
                "unit_price_display": _format_price(unit_price),
                "line_total_display": _format_price(line_total),
                "line_total": line_total,
            }
        )

    shipping_fee = 3000 if subtotal < 50000 else 0
    return {
        "items": items,
        "subtotal": subtotal,
        "subtotal_display": _format_price(subtotal),
        "shipping_fee": shipping_fee,
        "shipping_fee_display": (
            "무료" if shipping_fee == 0 else _format_price(shipping_fee)
        ),
        "grand_total_display": _format_price(subtotal + shipping_fee),
    }


@main.route("/")
def home():
    """쇼핑몰 메인 페이지를 보여줍니다."""
    response = (
        _public_supabase_client()
        .table("products")
        .select("id, name, price, sale_price, thumbnail_url")
        .eq("is_active", True)
        .eq("is_featured", True)
        .limit(4)
        .execute()
    )
    products = [
        _product_for_display(product) for product in (response.data or [])[:4]
    ]
    return render_template("index.html", products=products)


@main.route("/admin")
@login_required
@admin_required
def admin():
    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    today = date.today()
    today_start = datetime.combine(today, time.min).isoformat()
    tomorrow_start = datetime.combine(
        today + timedelta(days=1), time.min
    ).isoformat()

    today_orders_count = (
        client.table("orders")
        .select("id", count="exact", head=True)
        .gte("created_at", today_start)
        .lt("created_at", tomorrow_start)
        .neq("status", "cancelled")
        .execute()
    ).count
    if today_orders_count is None:
        raise RuntimeError("오늘 주문 건수를 조회하지 못했습니다.")

    today_revenue_orders = (
        client.table("orders")
        .select("total_amount")
        .gte("created_at", today_start)
        .lt("created_at", tomorrow_start)
        .in_("status", ["paid", "preparing", "shipped", "delivered"])
        .execute()
    )
    today_revenue = sum(
        (
            won_amount(order["total_amount"])
            for order in today_revenue_orders.data or []
        ),
        Decimal(0),
    )

    requested_refunds_count = (
        client.table("refunds")
        .select("id", count="exact", head=True)
        .eq("status", "requested")
        .execute()
    ).count
    if requested_refunds_count is None:
        raise RuntimeError("처리 대기 환불 건수를 조회하지 못했습니다.")

    profiles_count = (
        client.table("profiles")
        .select("id", count="exact", head=True)
        .execute()
    ).count
    if profiles_count is None:
        raise RuntimeError("전체 회원 수를 조회하지 못했습니다.")

    recent_orders_response = (
        client.table("orders")
        .select("profile_id, order_number, total_amount, status, created_at")
        .order("created_at", desc=True)
        .limit(5)
        .execute()
    )
    recent_orders = recent_orders_response.data or []
    profile_ids = list(
        dict.fromkeys(
            order["profile_id"]
            for order in recent_orders
            if order.get("profile_id")
        )
    )
    profiles_by_id = {}
    if profile_ids:
        recent_profiles_response = (
            client.table("profiles")
            .select("id, email")
            .in_("id", profile_ids)
            .execute()
        )
        profiles_by_id = {
            profile["id"]: profile.get("email", "")
            for profile in recent_profiles_response.data or []
        }

    for order in recent_orders:
        order["customer_email"] = profiles_by_id.get(
            order.get("profile_id"), ""
        )
        order["total_display"] = "{:,}원".format(
            int(won_amount(order["total_amount"]))
        )
        created_at = order.get("created_at")
        order["created_at_display"] = (
            created_at.replace("T", " ")[:16]
            if isinstance(created_at, str)
            else ""
        )
        order["status_label"], order["status_color"] = ORDER_STATUS_BADGES.get(
            order.get("status"), ("상태 확인 중", "secondary")
        )

    return render_template(
        "admin/dashboard.html",
        today_orders_count=today_orders_count,
        today_revenue_display="{:,}원".format(int(today_revenue)),
        requested_refunds_count=requested_refunds_count,
        profiles_count=profiles_count,
        recent_orders=recent_orders,
    )


@main.route("/admin/orders")
@login_required
@admin_required
def admin_orders():
    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    status = request.args.get("status", "").strip()
    if status not in ORDER_STATUS_BADGES:
        status = ""
    order_number = request.args.get("order_number", "").strip()
    email = request.args.get("email", "").strip()

    profiles_by_id = {}
    matching_profile_ids = None
    if email:
        profiles_response = (
            client.table("profiles")
            .select("id, email")
            .ilike("email", f"%{email}%")
            .execute()
        )
        profiles_by_id = {
            profile["id"]: profile.get("email", "")
            for profile in profiles_response.data or []
            if profile.get("id")
        }
        matching_profile_ids = list(profiles_by_id)

    orders_query = (
        client.table("orders")
        .select("id, profile_id, order_number, total_amount, status, created_at")
    )
    if status:
        orders_query = orders_query.eq("status", status)
    if order_number:
        orders_query = orders_query.ilike("order_number", f"%{order_number}%")
    if matching_profile_ids is not None:
        if matching_profile_ids:
            orders_query = orders_query.in_("profile_id", matching_profile_ids)
            orders_response = (
                orders_query.order("created_at", desc=True).execute()
            )
            orders = orders_response.data or []
        else:
            orders = []
    else:
        orders_response = orders_query.order("created_at", desc=True).execute()
        orders = orders_response.data or []

    if matching_profile_ids is None:
        profile_ids = list(
            dict.fromkeys(
                order["profile_id"]
                for order in orders
                if order.get("profile_id")
            )
        )
    else:
        profile_ids = matching_profile_ids
    if profile_ids and matching_profile_ids is None:
        profiles_response = (
            client.table("profiles")
            .select("id, email")
            .in_("id", profile_ids)
            .execute()
        )
        profiles_by_id = {
            profile["id"]: profile.get("email", "")
            for profile in profiles_response.data or []
        }

    for order in orders:
        order["customer_email"] = profiles_by_id.get(
            order.get("profile_id"), ""
        )
        order["total_display"] = "{:,}원".format(
            int(won_amount(order["total_amount"]))
        )
        created_at = order.get("created_at")
        order["created_at_display"] = (
            created_at.replace("T", " ")[:16]
            if isinstance(created_at, str)
            else ""
        )
        order["status_label"], order["status_color"] = ORDER_STATUS_BADGES.get(
            order.get("status"), ("상태 확인 중", "secondary")
        )

    return render_template(
        "admin/orders.html",
        orders=orders,
        status=status,
        order_number=order_number,
        email=email,
        order_statuses=ORDER_STATUS_BADGES,
        order_status_transitions=ORDER_STATUS_TRANSITIONS,
    )


@main.route("/admin/refunds")
@login_required
@admin_required
def admin_refunds():
    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    refunds_response = (
        client.table("refunds")
        .select(
            "id, category, reason, created_at, "
            "orders!refunds_order_id_fkey(order_number, total_amount)"
        )
        .eq("status", "requested")
        .order("created_at", desc=True)
        .execute()
    )
    refunds = refunds_response.data or []
    for refund in refunds:
        created_at = refund.get("created_at")
        refund["created_at_display"] = (
            created_at.replace("T", " ")[:16]
            if isinstance(created_at, str)
            else ""
        )
        order = refund.get("orders") or {}
        refund["order_number"] = order.get(
            "order_number",
            "주문번호 확인 불가",
        )
        total_amount = order.get("total_amount")
        refund["total_display"] = (
            "{:,}원".format(int(won_amount(total_amount)))
            if total_amount is not None
            else "금액 확인 필요"
        )

    return render_template("admin/refunds.html", refunds=refunds)


@main.route("/admin/refunds/<refund_id>/approve", methods=["POST"])
@login_required
@admin_required
def admin_refund_approve(refund_id):
    try:
        response = _trusted_supabase_client().rpc(
            "approve_refund",
            {"p_refund_id": refund_id},
        ).execute()
    except (APIError, RuntimeError):
        current_app.logger.exception("관리자 환불 승인에 실패했습니다.")
        return jsonify(error="환불 승인에 실패했습니다. 다시 시도해 주세요."), 500

    if response.data == "not_found":
        return jsonify(error="환불 신청을 찾을 수 없습니다."), 404
    if response.data == "conflict":
        return jsonify(error="이미 처리된 환불 신청입니다."), 409
    if response.data != "approved":
        current_app.logger.error("환불 승인 처리에서 예상하지 못한 응답을 받았습니다.")
        return jsonify(error="환불 승인에 실패했습니다. 다시 시도해 주세요."), 500

    return jsonify(message="환불이 승인되었습니다")


@main.route("/admin/orders/<order_id>")
@login_required
@admin_required
def admin_order_detail(order_id):
    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    order_response = (
        client.table("orders")
        .select(
            "id, profile_id, order_number, status, total_amount, shipping_fee, "
            "created_at, shipping_address, recipient_name, recipient_phone, "
            "order_items(product_name, color, size, quantity, price)"
        )
        .eq("id", order_id)
        .limit(1)
        .execute()
    )
    orders = order_response.data or []
    if not orders:
        return "주문을 찾을 수 없습니다.", 404

    order = orders[0]
    profile_response = (
        client.table("profiles")
        .select("email, created_at")
        .eq("id", order.get("profile_id"))
        .limit(1)
        .execute()
    )
    profiles = profile_response.data or []
    customer = profiles[0] if profiles else {}

    order["created_at_display"] = (
        order["created_at"].replace("T", " ")[:16]
        if isinstance(order.get("created_at"), str)
        else "정보 없음"
    )
    customer["created_at_display"] = (
        customer["created_at"].replace("T", " ")[:10]
        if isinstance(customer.get("created_at"), str)
        else "정보 없음"
    )
    order["total_display"] = "{:,}원".format(
        int(won_amount(order.get("total_amount")))
    )
    order["shipping_fee_display"] = "{:,}원".format(
        int(won_amount(order.get("shipping_fee")))
    )
    order["status_label"], order["status_color"] = ORDER_STATUS_BADGES.get(
        order.get("status"), ("상태 확인 중", "secondary")
    )
    for item in order.get("order_items") or []:
        item["price_display"] = "{:,}원".format(
            int(won_amount(item.get("price")))
        )

    return render_template(
        "admin/order_detail.html",
        order=order,
        customer=customer,
        order_status_transitions=ORDER_STATUS_TRANSITIONS,
    )


@main.route("/admin/orders/<order_id>/status", methods=["POST"])
@login_required
@admin_required
def admin_order_status(order_id):
    client = get_authenticated_supabase_client()
    if client is None:
        return jsonify(error="로그인이 만료되었습니다. 다시 로그인해 주세요."), 401

    payload = request.get_json(silent=True) if request.is_json else None
    requested_status = payload.get("status") if isinstance(payload, dict) else None

    try:
        current_order_response = (
            client.table("orders")
            .select("status")
            .eq("id", order_id)
            .limit(1)
            .execute()
        )
        current_orders = current_order_response.data or []
        if not current_orders:
            return jsonify(error="주문을 찾을 수 없습니다."), 404

        current_status = current_orders[0].get("status")
        if ORDER_STATUS_TRANSITIONS.get(current_status) != requested_status:
            return jsonify(error="잘못된 상태 변경입니다"), 400

        update_response = (
            client.table("orders")
            .update({"status": requested_status})
            .eq("id", order_id)
            .eq("status", current_status)
            .select("status")
            .execute()
        )
    except APIError:
        current_app.logger.exception("관리자 주문 상태 변경에 실패했습니다.")
        return jsonify(error="주문 상태를 변경하지 못했습니다. 다시 시도해 주세요."), 500

    updated_orders = update_response.data or []
    if not updated_orders:
        return jsonify(error="잘못된 상태 변경입니다"), 400

    updated_status = updated_orders[0]["status"]
    status_label, status_color = ORDER_STATUS_BADGES[updated_status]
    return jsonify(
        status=updated_status,
        status_label=status_label,
        status_color=status_color,
        next_status=ORDER_STATUS_TRANSITIONS.get(updated_status),
    )


@main.route("/admin/products", methods=["GET", "POST"])
@login_required
@admin_required
def admin_products():
    client = get_authenticated_supabase_client()
    if client is None:
        if request.method == "POST":
            return jsonify(error="로그인이 만료되었습니다. 다시 로그인해 주세요."), 401
        return redirect(url_for("auth.login", error="session_expired"))

    if request.method == "POST":
        name = request.form.get("name", "").strip()
        category_id_value = request.form.get("category_id", "").strip()
        image_url = request.form.get("image_url", "").strip()
        description = request.form.get("description", "").strip() or None

        if not name or not category_id_value or not image_url:
            return jsonify(error="이름, 카테고리, 이미지 URL을 입력해 주세요."), 400

        try:
            category_id = int(category_id_value)
        except ValueError:
            return jsonify(error="카테고리를 선택해 주세요."), 400
        if category_id <= 0:
            return jsonify(error="카테고리를 선택해 주세요."), 400

        try:
            price = Decimal(request.form.get("price", "").strip())
        except (InvalidOperation, ValueError):
            return jsonify(error="정가는 0보다 큰 숫자로 입력해 주세요."), 400
        if not price.is_finite() or price <= 0:
            return jsonify(error="정가는 0보다 큰 숫자로 입력해 주세요."), 400

        sale_price_value = request.form.get("sale_price", "").strip()
        sale_price = None
        if sale_price_value:
            try:
                sale_price = Decimal(sale_price_value)
            except (InvalidOperation, ValueError):
                return jsonify(error="판매가를 올바른 숫자로 입력해 주세요."), 400
            if (
                not sale_price.is_finite()
                or sale_price < 0
                or sale_price > price
            ):
                return jsonify(error="판매가는 0 이상 정가 이하로 입력해 주세요."), 400

        try:
            image_parts = urlsplit(image_url)
        except ValueError:
            return jsonify(error="이미지 URL을 올바르게 입력해 주세요."), 400
        if (
            image_parts.scheme not in {"http", "https"}
            or not image_parts.hostname
            or image_parts.username is not None
            or image_parts.password is not None
        ):
            return jsonify(error="이미지 URL은 올바른 HTTP 또는 HTTPS 주소여야 합니다."), 400

        try:
            category_response = (
                client.table("categories")
                .select("id, name")
                .eq("id", category_id)
                .limit(1)
                .execute()
            )
            category_rows = category_response.data or []
            if not category_rows:
                return jsonify(error="선택한 카테고리를 찾을 수 없습니다."), 400

            product_response = (
                client.table("products")
                .insert(
                    {
                        "name": name,
                        "category_id": category_id,
                        "price": format(price, "f"),
                        "sale_price": (
                            format(sale_price, "f")
                            if sale_price is not None
                            else None
                        ),
                        "description": description,
                        "thumbnail_url": image_url,
                        "is_active": True,
                        "product_images": [
                            {
                                "image_url": image_url,
                                "is_representative": True,
                                "sort_order": 0,
                            }
                        ],
                    }
                )
                .select("id, name, category_id, price, sale_price, is_active")
                .single()
                .execute()
            )
        except APIError:
            current_app.logger.exception("관리자 상품 등록에 실패했습니다.")
            return jsonify(error="상품을 등록하지 못했습니다. 입력 정보를 확인해 주세요."), 500

        product = product_response.data
        if not product:
            current_app.logger.error("상품 등록 응답에 상품 정보가 없습니다.")
            return jsonify(error="상품 등록 결과를 확인하지 못했습니다."), 500
        product["category"] = category_rows[0]["name"]
        product["description"] = description
        product["image_url"] = image_url
        product["price_display"] = "{:,}원".format(
            int(won_amount(product["price"]))
        )
        return jsonify(product=product), 201

    products_response = (
        client.table("products")
        .select(
            "id, name, category_id, price, sale_price, description, "
            "thumbnail_url, is_active"
        )
        .order("created_at", desc=True)
        .execute()
    )
    categories_response = client.table("categories").select("id, name").execute()
    options_response = (
        client.table("product_options")
        .select("product_id, stock")
        .execute()
    )
    category_names = {
        category["id"]: category["name"]
        for category in categories_response.data or []
    }
    stock_by_product = {}
    for option in options_response.data or []:
        product_id = option["product_id"]
        stock_by_product[product_id] = (
            stock_by_product.get(product_id, 0) + option["stock"]
        )

    product_rows = products_response.data or []
    product_ids = [product["id"] for product in product_rows]
    images_by_product = {}
    if product_ids:
        images_response = (
            client.table("product_images")
            .select("product_id, image_url, is_representative, sort_order")
            .in_("product_id", product_ids)
            .order("sort_order")
            .execute()
        )
        for image in images_response.data or []:
            images_by_product.setdefault(image["product_id"], []).append(image)

    products = []
    for product in product_rows:
        product["category"] = category_names.get(product.get("category_id"))
        product_images = images_by_product.get(product["id"], [])
        representative_image = next(
            (
                image
                for image in product_images
                if image["is_representative"]
            ),
            product_images[0] if product_images else None,
        )
        product["image_url"] = (
            representative_image["image_url"]
            if representative_image
            else product.get("thumbnail_url") or ""
        )
        product["price_display"] = "{:,}원".format(
            int(won_amount(product["price"]))
        )
        product["stock"] = stock_by_product.get(product["id"], 0)
        products.append(product)

    return render_template(
        "admin/products.html",
        products=products,
        categories=categories_response.data or [],
        active_page="products",
    )


@main.route("/admin/products/<product_id>", methods=["PATCH"])
@login_required
@admin_required
def admin_product_update(product_id):
    client = get_authenticated_supabase_client()
    if client is None:
        return jsonify(error="로그인이 만료되었습니다. 다시 로그인해 주세요."), 401

    name = request.form.get("name", "").strip()
    category_id_value = request.form.get("category_id", "").strip()
    image_url = request.form.get("image_url", "").strip()
    description = request.form.get("description", "").strip() or None

    if not name or not category_id_value or not image_url:
        return jsonify(error="이름, 카테고리, 이미지 URL을 입력해 주세요."), 400

    try:
        category_id = int(category_id_value)
    except ValueError:
        return jsonify(error="카테고리를 선택해 주세요."), 400
    if category_id <= 0:
        return jsonify(error="카테고리를 선택해 주세요."), 400

    try:
        price = Decimal(request.form.get("price", "").strip())
    except (InvalidOperation, ValueError):
        return jsonify(error="정가는 0보다 큰 숫자로 입력해 주세요."), 400
    if not price.is_finite() or price <= 0:
        return jsonify(error="정가는 0보다 큰 숫자로 입력해 주세요."), 400

    sale_price_value = request.form.get("sale_price", "").strip()
    sale_price = None
    if sale_price_value:
        try:
            sale_price = Decimal(sale_price_value)
        except (InvalidOperation, ValueError):
            return jsonify(error="판매가를 올바른 숫자로 입력해 주세요."), 400
        if (
            not sale_price.is_finite()
            or sale_price < 0
            or sale_price > price
        ):
            return jsonify(error="판매가는 0 이상 정가 이하로 입력해 주세요."), 400

    try:
        image_parts = urlsplit(image_url)
    except ValueError:
        return jsonify(error="이미지 URL을 올바르게 입력해 주세요."), 400
    if (
        image_parts.scheme not in {"http", "https"}
        or not image_parts.hostname
        or image_parts.username is not None
        or image_parts.password is not None
    ):
        return jsonify(error="이미지 URL은 올바른 HTTP 또는 HTTPS 주소여야 합니다."), 400

    try:
        category_response = (
            client.table("categories")
            .select("id, name")
            .eq("id", category_id)
            .limit(1)
            .execute()
        )
        category_rows = category_response.data or []
        if not category_rows:
            return jsonify(error="선택한 카테고리를 찾을 수 없습니다."), 400

        product_response = (
            client.table("products")
            .update(
                {
                    "name": name,
                    "category_id": category_id,
                    "price": format(price, "f"),
                    "sale_price": (
                        format(sale_price, "f")
                        if sale_price is not None
                        else None
                    ),
                    "description": description,
                    "thumbnail_url": image_url,
                }
            )
            .eq("id", product_id)
            .select("id, name, category_id, price, sale_price")
            .execute()
        )
        updated_products = product_response.data or []
        if not updated_products:
            return jsonify(error="수정할 상품을 찾을 수 없습니다."), 404

        images_response = (
            client.table("product_images")
            .select("id, is_representative, sort_order")
            .eq("product_id", product_id)
            .order("sort_order")
            .execute()
        )
        images = images_response.data or []
        representative_image = next(
            (image for image in images if image["is_representative"]),
            images[0] if images else None,
        )
        if representative_image:
            image_changes = {"image_url": image_url}
            if not representative_image["is_representative"]:
                image_changes["is_representative"] = True
            (
                client.table("product_images")
                .update(image_changes)
                .eq("id", representative_image["id"])
                .execute()
            )
        else:
            client.table("product_images").insert(
                {
                    "product_id": product_id,
                    "image_url": image_url,
                    "is_representative": True,
                    "sort_order": 0,
                }
            ).execute()
    except APIError:
        current_app.logger.exception("관리자 상품 수정에 실패했습니다.")
        return jsonify(error="상품을 수정하지 못했습니다. 입력 정보를 확인해 주세요."), 500

    product = updated_products[0]
    product["category"] = category_rows[0]["name"]
    product["description"] = description
    product["image_url"] = image_url
    product["price_display"] = "{:,}원".format(
        int(won_amount(product["price"]))
    )
    return jsonify(product=product)


@main.route("/admin/products/<product_id>/toggle", methods=["POST"])
@login_required
@admin_required
def admin_product_toggle(product_id):
    client = get_authenticated_supabase_client()
    if client is None:
        return jsonify(error="로그인이 만료되었습니다. 다시 로그인해 주세요."), 401

    try:
        current_product_response = (
            client.table("products")
            .select("id, is_active")
            .eq("id", product_id)
            .limit(1)
            .execute()
        )
        current_products = current_product_response.data or []
        if not current_products:
            return jsonify(error="수정할 상품을 찾을 수 없습니다."), 404

        updated_products = (
            client.table("products")
            .update({"is_active": not current_products[0]["is_active"]})
            .eq("id", product_id)
            .select("id, is_active")
            .execute()
        ).data or []
        if not updated_products:
            return jsonify(error="수정할 상품을 찾을 수 없습니다."), 404
    except APIError:
        current_app.logger.exception("관리자 상품 활성 상태 변경에 실패했습니다.")
        return jsonify(error="상품 상태를 변경하지 못했습니다. 다시 시도해 주세요."), 500

    return jsonify(product=updated_products[0])


@main.route("/products")
def product_list():
    products = (
        _public_supabase_client()
        .table("products")
        .select("id, name, price, sale_price, thumbnail_url")
        .eq("is_active", True)
        .order("created_at", desc=True)
        .execute()
    )
    return render_template(
        "products.html",
        products=[
            _product_for_display(product) for product in (products.data or [])
        ],
    )


@main.route("/products/<product_id>", methods=["GET"])
def product_detail(product_id):
    client = _public_supabase_client()
    result = (
        client.table("products")
        .select("id, name, description, price, sale_price, thumbnail_url")
        .eq("id", product_id)
        .eq("is_active", True)
        .limit(1)
        .execute()
    )
    if not result.data:
        return render_template(
            "product_error.html", message="상품을 찾을 수 없습니다."
        ), 404

    product = _product_for_display(result.data[0])
    option_result = (
        client.table("product_options")
        .select("color")
        .eq("product_id", product_id)
        .order("color")
        .execute()
    )
    colors = list(
        dict.fromkeys(
            option["color"]
            for option in (option_result.data or [])
            if option.get("color")
        )
    )
    alert_messages = {
        "cart_added": ("success", "장바구니에 상품을 담았습니다."),
        "option_unavailable": ("danger", "선택한 옵션을 찾을 수 없습니다."),
        "stock_insufficient": ("danger", "선택한 옵션의 재고가 부족합니다."),
        "invalid_selection": ("danger", "색상, 사이즈와 수량을 확인해 주세요."),
        "cart_changed": ("warning", "장바구니를 변경하지 못했습니다. 다시 시도해 주세요."),
        "cart_failed": ("danger", "장바구니 저장 결과를 확인하지 못했습니다. 장바구니를 확인해 주세요."),
    }
    alert = alert_messages.get(request.args.get("notice"))
    return render_template(
        "product_detail.html",
        product=product,
        colors=colors,
        alert=alert,
    )


@main.route("/products/<product_id>/options")
def product_options(product_id):
    color = request.args.get("color", "").strip()
    if not color:
        return jsonify(error="색상을 선택해 주세요."), 400

    result = (
        _public_supabase_client()
        .table("product_options")
        .select("id, size, stock")
        .eq("product_id", product_id)
        .eq("color", color)
        .order("size")
        .execute()
    )
    return jsonify(
        options=[
            {
                "id": option["id"],
                "size": option["size"],
                "stock": option["stock"],
            }
            for option in (result.data or [])
        ]
    )


@main.route("/cart")
@login_required
def cart():
    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    response = (
        client.table("carts")
        .select(
            "id, product_id, option_id, quantity, "
            "products!carts_product_id_fkey(name, thumbnail_url, price, sale_price), "
            "product_options!cart_option_product_fk(color, size, stock, additional_price)"
        )
        .eq("profile_id", session["user_id"])
        .order("created_at", desc=True)
        .execute()
    )
    items = []
    total_price = 0
    has_out_of_stock = False
    available_options_by_product = {}
    for item in response.data or []:
        product = item["products"]
        option = item["product_options"]
        product_id = item["product_id"]
        if product_id not in available_options_by_product:
            option_response = (
                client.table("product_options")
                .select("id, color, size")
                .eq("product_id", product_id)
                .execute()
            )
            available_options_by_product[product_id] = sorted(
                option_response.data or [],
                key=lambda available_option: (
                    available_option["color"],
                    available_option["size"],
                ),
            )
        available_options = available_options_by_product[product_id]
        unit_price = _unit_price(product, option)
        line_total = unit_price * item["quantity"]
        total_price += line_total
        stock = option["stock"]
        has_out_of_stock = has_out_of_stock or stock == 0
        items.append(
            {
                **item,
                "product_name": product["name"],
                "thumbnail_url": product["thumbnail_url"],
                "color": option["color"],
                "size": option["size"],
                "stock": stock,
                "colors": sorted(
                    {
                        available_option["color"]
                        for available_option in available_options
                    }
                ),
                "available_options": available_options,
                "unit_price": unit_price,
                "line_total": line_total,
                "unit_price_display": _format_price(unit_price),
                "line_total_display": _format_price(line_total),
            }
        )

    shipping_fee = 3000 if total_price < 50000 else 0
    return render_template(
        "cart.html",
        items=items,
        total_price=total_price,
        total_price_display=_format_price(total_price),
        shipping_fee=shipping_fee,
        shipping_fee_display="무료" if shipping_fee == 0 else _format_price(shipping_fee),
        grand_total_display=_format_price(total_price + shipping_fee),
        has_out_of_stock=has_out_of_stock,
    )


@main.route("/order/checkout", methods=["GET"])
@login_required
def order_checkout():
    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    checkout_data = _checkout_cart_data(client, session["user_id"])
    if checkout_data is None:
        return redirect(url_for("main.cart"))
    if any(item["stock"] == 0 for item in checkout_data["items"]):
        return redirect(url_for("main.cart"))

    return render_template(
        "checkout.html",
        **checkout_data,
        form_values={
            "recipient_name": "",
            "phone_number": "",
            "postcode": "",
            "address": "",
            "address_detail": "",
            "memo": "",
        },
        errors={},
        order_created=False,
        order_number=None,
        toss_payment_enabled=_toss_payment_enabled(),
    )


@main.route("/order/create", methods=["POST"])
@login_required
def create_order():
    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    checkout_data = _checkout_cart_data(client, session["user_id"])
    if checkout_data is None:
        if request.is_json:
            return jsonify(success=False, message="장바구니가 비어 있습니다."), 409
        return redirect(url_for("main.cart"))

    if any(item["stock"] == 0 for item in checkout_data["items"]):
        if request.is_json:
            return (
                jsonify(
                    success=False,
                    message="품절된 상품이 있어 주문할 수 없습니다",
                ),
                409,
            )
        return redirect(url_for("main.cart"))

    payload = request.get_json(silent=True) if request.is_json else request.form
    if not hasattr(payload, "get"):
        return jsonify(success=False, message="요청 정보를 확인해 주세요."), 400

    def read_text(field, alternate=None):
        value = payload.get(field)
        if value is None and alternate:
            value = payload.get(alternate)
        return value.strip() if isinstance(value, str) else ""

    form_values = {
        "recipient_name": read_text("recipient_name"),
        "phone_number": read_text("phone_number", "recipient_phone"),
        "postcode": read_text("postcode"),
        "address": read_text("address", "shipping_address"),
        "address_detail": read_text("address_detail"),
        "memo": read_text("memo"),
    }
    shipping_address_parts = [
        f"({form_values['postcode']})" if form_values["postcode"] else "",
        form_values["address"],
        form_values["address_detail"],
    ]
    shipping_address = " ".join(
        part for part in shipping_address_parts if part
    )
    errors = {}
    if not form_values["recipient_name"]:
        errors["recipient_name"] = "수령인 이름을 입력해 주세요."
    if not re.fullmatch(r"010-\d{4}-\d{4}", form_values["phone_number"]):
        errors["phone_number"] = "휴대폰 번호를 010-0000-0000 형식으로 입력해 주세요."
    if len(form_values["address"]) < 5:
        errors["address"] = "배송 주소를 5자 이상 입력해 주세요."

    for item in checkout_data["items"]:
        quantity = item["quantity"]
        if isinstance(quantity, bool) or not isinstance(quantity, int) or quantity < 1:
            errors["cart"] = "장바구니 수량을 확인해 주세요."
            break
        if quantity > item["stock"]:
            errors["cart"] = (
                f"{item['product_name']}의 수량이 현재 재고({item['stock']}개)를 "
                "초과합니다."
            )
            break

    if errors:
        validation_status = 409 if "cart" in errors else 400
        if request.is_json:
            return jsonify(success=False, errors=errors), validation_status
        return render_template(
            "checkout.html",
            **checkout_data,
            form_values=form_values,
            errors=errors,
            order_created=False,
            order_number=None,
            toss_payment_enabled=_toss_payment_enabled(),
        ), validation_status

    toss_payment_enabled = _toss_payment_enabled()
    if not toss_payment_enabled:
        message = "토스페이먼츠 API 개별 테스트 연동 키를 서버 환경 변수에 설정해 주세요."
        if request.is_json:
            return jsonify(success=False, message=message), 403
        errors["payment"] = message
        return render_template(
            "checkout.html",
            **checkout_data,
            form_values=form_values,
            errors=errors,
            order_created=False,
            order_number=None,
            toss_payment_enabled=False,
        ), 403

    def order_failure(message, status):
        if request.is_json:
            return jsonify(success=False, message=message), status
        return (
            render_template(
                "checkout.html",
                **checkout_data,
                form_values=form_values,
                errors={"payment": message},
                order_created=False,
                order_number=None,
                toss_payment_enabled=toss_payment_enabled,
            ),
            status,
        )

    order_number = f"VF-{uuid.uuid4().hex.upper()}"
    try:
        order_response = (
            client.table("orders")
            .insert(
                {
                    "profile_id": session["user_id"],
                    "order_number": order_number,
                    "status": "pending",
                    "shipping_address": shipping_address,
                    "recipient_name": form_values["recipient_name"],
                    "recipient_phone": form_values["phone_number"],
                }
            )
            .select("id, order_number")
            .execute()
        )
    except (APIError, httpx.HTTPError):
        current_app.logger.exception("사용자 권한 주문 INSERT 실패")
        return order_failure("주문을 생성하지 못했습니다.", 502)
    if not order_response.data or not order_response.data[0].get("id"):
        current_app.logger.error("주문 INSERT 응답에 주문 ID가 없습니다.")
        return order_failure("주문을 생성하지 못했습니다.", 502)

    order_id = order_response.data[0]["id"]
    order_items = [
        {
            "order_id": order_id,
            "product_id": item["product_id"],
            "option_id": item["option_id"],
            "product_name": item["product_name"],
            "color": item["color"],
            "size": item["size"],
            "quantity": item["quantity"],
            "price": item["unit_price"],
        }
        for item in checkout_data["items"]
    ]
    try:
        order_items_response = (
            client.table("order_items")
            .insert(order_items)
            .select("id, order_id")
            .execute()
        )
    except (APIError, httpx.HTTPError):
        current_app.logger.exception("사용자 권한 order_items INSERT 실패")
        return order_failure(
            "주문 항목 저장에 실패했습니다. 생성된 주문은 자동으로 취소되지 않았습니다.",
            502,
        )
    if len(order_items_response.data or []) != len(order_items):
        current_app.logger.error("order_items INSERT 응답 행 수가 일치하지 않습니다.")
        return order_failure(
            "주문 항목 저장에 실패했습니다. 생성된 주문은 자동으로 취소되지 않았습니다.",
            502,
        )

    try:
        trusted_client = _trusted_supabase_client()
        owned_order_response = (
            client.table("orders")
            .select("id, profile_id, status")
            .eq("id", order_id)
            .eq("profile_id", session["user_id"])
            .eq("status", "pending")
            .limit(1)
            .execute()
        )
        if not owned_order_response.data:
            return order_failure("주문을 확인할 수 없습니다.", 409)

        order_items_response = (
            client.table("order_items")
            .select("id, order_id, product_id, option_id, quantity, price")
            .eq("order_id", order_id)
            .execute()
        )
        if len(order_items_response.data or []) != len(order_items):
            return order_failure("주문 상품을 확인할 수 없습니다.", 409)

        subtotal, validation_error = _validate_order_items_current(
            client, order_items_response.data
        )
        if validation_error:
            return order_failure(validation_error, 409)

        shipping_fee = 3000 if subtotal < 50000 else 0
        try:
            calculated_total = int(won_amount(subtotal + shipping_fee))
        except ValueError:
            return order_failure("주문 금액을 확인할 수 없습니다.", 409)
        amount_response = (
            trusted_client.table("orders")
            .update(
                {
                    "total_amount": calculated_total,
                    "shipping_fee": shipping_fee,
                }
            )
            .eq("id", order_id)
            .eq("profile_id", session["user_id"])
            .eq("status", "pending")
            .select("id")
            .execute()
        )
        if len(amount_response.data or []) != 1:
            return order_failure("주문 금액을 저장하지 못했습니다.", 409)
    except (APIError, httpx.HTTPError, RuntimeError):
        current_app.logger.exception("주문 최종 처리 실패")
        return order_failure(
            "주문 처리 요청이 실패했습니다. 일부 변경은 자동 취소되지 않습니다.",
            502,
        )

    return redirect(url_for("main.toss_payment_checkout", order_id=order_id))


@main.route("/order/payment/<order_id>")
@main.route("/payment/checkout/<order_id>")
@login_required
def toss_payment_checkout(order_id):
    if not _toss_payment_enabled():
        return render_template(
            "product_error.html",
            message="토스페이먼츠 결제 설정을 확인할 수 없습니다.",
        ), 503

    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))
    order_response = (
        client.table("orders")
        .select(
            "id, order_number, status, total_amount, shipping_fee, "
            "recipient_name, recipient_phone, payment_key"
        )
        .eq("id", order_id)
        .eq("profile_id", session["user_id"])
        .eq("status", "pending")
        .limit(1)
        .execute()
    )
    if not order_response.data:
        return render_template(
            "product_error.html",
            message="결제할 주문을 찾을 수 없습니다.",
        ), 404

    order = order_response.data[0]
    if order.get("payment_key"):
        return render_template(
            "product_error.html",
            message="이미 처리 중인 결제입니다. 다시 결제하지 말고 관리자에게 문의해 주세요.",
        ), 409
    items_response = (
        client.table("order_items")
        .select("product_id, option_id, product_name, quantity, price")
        .eq("order_id", order_id)
        .execute()
    )
    items = items_response.data or []
    if not items:
        return render_template(
            "product_error.html",
            message="주문 상품을 확인할 수 없어 결제를 진행할 수 없습니다.",
        ), 409
    amounts = order_amounts(order, items)
    if amounts is None:
        return render_template(
            "product_error.html",
            message="주문 금액을 확인할 수 없습니다. 관리자에게 문의해 주세요.",
        ), 409
    if amounts[2] != won_amount(order["total_amount"]):
        return render_template(
            "product_error.html",
            message="이전 방식으로 저장된 주문입니다. 기존 결제 여부를 확인한 뒤 장바구니에서 새로 주문해 주세요.",
        ), 409
    if amounts[2] == 0:
        return _render_payment_page(order, items)
    order_number = order.get("order_number")
    secret_key = _toss_payment_keys()[1]
    if not isinstance(order_number, str) or not order_number or not secret_key:
        current_app.logger.error("결제 조회에 필요한 주문 또는 서버 설정이 없습니다.")
        return render_template(
            "product_error.html",
            message="결제 정보를 확인할 수 없습니다. 관리자에게 문의해 주세요.",
        ), 503
    try:
        previous_payment = _get_toss_payment_by_order_id(order_number, secret_key)
    except (requests.RequestException, ValueError):
        current_app.logger.error("토스 결제 조회 및 복구 확인 필요: order=%s", order_number)
        return render_template(
            "product_error.html",
            message="결제 상태를 확인하지 못했습니다. 다시 결제하지 말고 관리자에게 문의해 주세요.",
        ), 502
    if previous_payment is not None:
        current_app.logger.error("기존 토스 결제 확인 및 복구 필요: order=%s", order_number)
        return render_template(
            "product_error.html",
            message="기존 결제 내역이 있습니다. 다시 결제하지 말고 관리자에게 확인을 요청해 주세요.",
        ), 409
    try:
        _, validation_error = _validate_order_items_current(client, items)
    except (APIError, httpx.HTTPError):
        current_app.logger.exception("결제 전 주문 상품 확인에 실패했습니다.")
        return render_template(
            "product_error.html", message="주문 상품을 확인할 수 없습니다. 잠시 후 다시 시도해 주세요."
        ), 502
    if validation_error:
        return render_template("product_error.html", message=validation_error), 409
    return _render_payment_page(order, items)


@main.route("/order/payment/fail")
@main.route("/payment/fail")
def toss_payment_fail():
    message = request.args.get("message", "").strip()
    if not message:
        message = (
            "결제가 취소되었습니다."
            if request.args.get("code") == "PAY_PROCESS_CANCELED"
            else "결제를 완료하지 못했습니다."
        )
    return render_template("payment_fail.html", message=message)


@main.route("/payment/cancel/<order_id>", methods=["POST"])
@login_required
def cancel_payment(order_id):
    token = request.form.get("csrf_token", "")
    expected_token = session.get("payment_cancel_csrf")
    if (
        set(request.form) != {"csrf_token"}
        or len(request.form.getlist("csrf_token")) != 1
        or not isinstance(expected_token, str)
        or not expected_token
        or not expected_token.isascii()
        or not token.isascii()
        or not hmac.compare_digest(token, expected_token)
    ):
        return render_template(
            "product_error.html", message="취소 요청을 확인할 수 없습니다."
        ), 403
    if not _toss_payment_enabled():
        return render_template(
            "product_error.html", message="토스페이먼츠 테스트 결제 설정을 확인할 수 없습니다."
        ), 503

    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))
    try:
        response = (
            client.table("orders")
            .select("id, profile_id, order_number, status, payment_key, total_amount")
            .eq("id", order_id)
            .eq("profile_id", session["user_id"])
            .limit(1)
            .execute()
        )
    except (APIError, httpx.HTTPError):
        current_app.logger.error("결제 취소 주문 조회 실패: order=%s", order_id)
        return render_template(
            "product_error.html", message="주문을 확인하지 못했습니다."
        ), 502
    if not response.data or response.data[0]["profile_id"] != session["user_id"]:
        return render_template(
            "product_error.html", message="취소할 주문을 찾을 수 없습니다."
        ), 404

    order = response.data[0]
    if order["status"] != "paid" or not order.get("payment_key"):
        return render_template(
            "product_error.html", message="결제 완료된 주문만 취소할 수 있습니다."
        ), 409
    try:
        expected_amount = won_amount(order["total_amount"])
        if expected_amount <= 0:
            raise ValueError
        trusted_client = _trusted_supabase_client()
    except (ValueError, RuntimeError):
        current_app.logger.error("결제 취소 설정 또는 금액 확인 실패: order=%s", order_id)
        return render_template(
            "product_error.html", message="결제 취소 정보를 확인할 수 없습니다."
        ), 503

    secret_key = _toss_payment_keys()[1]
    try:
        payment = _get_toss_payment(order["payment_key"], secret_key)
    except (requests.RequestException, ValueError):
        current_app.logger.error("토스 취소 전 결제 상태 확인 필요: order=%s", order_id)
        return render_template(
            "product_error.html",
            message="결제 상태를 확인하지 못했습니다. 관리자에게 조회를 요청해 주세요.",
        ), 502
    if not _matches_toss_payment(payment, order, expected_amount):
        current_app.logger.error("토스 취소 전 결제 정보 불일치: order=%s", order_id)
        return render_template(
            "product_error.html",
            message="결제 정보가 일치하지 않습니다. 관리자에게 확인을 요청해 주세요.",
        ), 409

    if payment.get("status") == "DONE":
        try:
            fully_refundable = won_amount(payment.get("balanceAmount")) == expected_amount
        except ValueError:
            fully_refundable = False
        if not fully_refundable:
            return render_template(
                "product_error.html",
                message="전체 취소할 수 없는 결제입니다. 관리자에게 확인을 요청해 주세요.",
            ), 409
        try:
            payment = _cancel_toss_payment(
                order["payment_key"], order["order_number"], secret_key
            )
        except (requests.RequestException, ValueError):
            current_app.logger.error("토스 취소 결과 확인 및 복구 필요: order=%s", order_id)
            return render_template(
                "product_error.html",
                message="취소 결과를 확인하지 못했습니다. 다시 요청하지 말고 관리자에게 조회 및 복구를 요청해 주세요.",
            ), 502

    if not _matches_toss_payment(payment, order, expected_amount) or not _is_full_cancellation(
        payment, expected_amount
    ):
        current_app.logger.error("토스 전체 취소 확인 및 복구 필요: order=%s", order_id)
        return render_template(
            "product_error.html",
            message="전체 취소를 확인하지 못했습니다. 다시 요청하지 말고 관리자에게 조회 및 복구를 요청해 주세요.",
        ), 409

    try:
        result = trusted_client.rpc(
            "cancel_payment",
            {
                "p_order_id": order["id"],
                "p_profile_id": order["profile_id"],
                "p_payment_key": order["payment_key"],
            },
        ).execute()
    except (APIError, httpx.HTTPError, RuntimeError):
        current_app.logger.error("토스 취소 후 RPC 복구 필요: order=%s", order_id)
        result = None
    if result is None or result.data not in ("applied", "already_applied"):
        current_app.logger.error("토스 취소 후 주문 상태 확인 및 복구 필요: order=%s", order_id)
        return render_template(
            "product_error.html",
            message="결제 취소는 확인했지만 주문 처리가 완료되지 않았습니다. 다시 요청하지 말고 관리자에게 조회 및 복구를 요청해 주세요.",
        ), 502
    return redirect(url_for("main.order_complete", order_id=order_id))


@main.route("/order/payment/success")
@main.route("/payment/success")
@login_required
def toss_payment_success():
    if not _toss_payment_enabled():
        return render_template(
            "product_error.html",
            message="토스페이먼츠 테스트 결제 설정을 확인할 수 없습니다.",
        ), 503

    order_number = request.args.get("orderId", "")
    payment_key = request.args.get("paymentKey", "")
    amount_value = request.args.get("amount", "")
    if not order_number or not payment_key:
        return render_template(
            "product_error.html",
            message="결제 응답 정보가 올바르지 않습니다.",
        ), 400
    try:
        if not re.fullmatch(r"[0-9]{1,16}", amount_value):
            raise ValueError
        received_amount = won_amount(amount_value)
    except ValueError:
        return render_template(
            "product_error.html",
            message="결제 금액을 확인할 수 없습니다.",
        ), 400

    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))
    order_response = (
        client.table("orders")
        .select(
            "id, profile_id, order_number, status, total_amount, shipping_fee, payment_key"
        )
        .eq("order_number", order_number)
        .eq("profile_id", session["user_id"])
        .limit(1)
        .execute()
    )
    if not order_response.data:
        return render_template(
            "product_error.html",
            message="결제 주문 정보를 확인할 수 없습니다.",
        ), 404

    order = order_response.data[0]
    if order["profile_id"] != session["user_id"]:
        return render_template(
            "product_error.html",
            message="결제 주문 정보를 확인할 수 없습니다.",
        ), 404
    try:
        expected_amount = won_amount(order["total_amount"])
    except ValueError:
        current_app.logger.error("저장된 주문 금액이 올바르지 않습니다: order=%s", order_number)
        return render_template(
            "product_error.html",
            message="주문 금액을 확인할 수 없습니다. 고객센터에 문의해 주세요.",
        ), 409
    if expected_amount <= 0:
        return render_template(
            "product_error.html",
            message="무료 주문은 지원하지 않습니다." if expected_amount == 0 else "결제 금액을 확인할 수 없습니다.",
        ), 409
    if received_amount != expected_amount:
        current_app.logger.warning(
            "토스 결제 금액 불일치: order=%s expected=%s received=%s",
            order_number,
            expected_amount,
            received_amount,
        )
        return render_template(
            "product_error.html",
            message="결제 금액이 주문 금액과 일치하지 않습니다. 고객센터에 문의해 주세요.",
        ), 400
    if order["status"] == "paid" and order.get("payment_key") == payment_key:
        return redirect(url_for("main.order_complete", order_id=order["id"]))
    if order["status"] != "pending":
        return render_template(
            "product_error.html",
            message="현재 주문 상태에서는 결제를 완료할 수 없습니다.",
        ), 409
    if order.get("payment_key"):
        return render_template(
            "product_error.html",
            message="이미 처리 중인 결제입니다. 다시 결제하지 말고 관리자에게 문의해 주세요.",
        ), 409

    try:
        items_response = (
            client.table("order_items")
            .select("quantity, price")
            .eq("order_id", order["id"])
            .execute()
        )
    except (APIError, httpx.HTTPError):
        current_app.logger.error("결제 전 주문 상품 조회 실패: order=%s", order_number)
        return render_template(
            "product_error.html",
            message="주문 상품을 확인할 수 없습니다. 잠시 후 다시 시도해 주세요.",
        ), 502
    amounts = order_amounts(order, items_response.data or [])
    if amounts is None or amounts[2] != expected_amount:
        current_app.logger.error("주문 상품과 결제 금액 불일치: order=%s", order_number)
        return render_template(
            "product_error.html",
            message="주문 금액을 확인할 수 없습니다. 고객센터에 문의해 주세요.",
        ), 409

    secret_key = _toss_payment_keys()[1]
    if not secret_key:
        return render_template(
            "product_error.html",
            message="결제 서버 설정을 확인할 수 없습니다. 고객센터에 문의해 주세요.",
        ), 503
    try:
        trusted_client = _trusted_supabase_client()
    except RuntimeError:
        current_app.logger.error("결제 후처리 서버 설정 확인 실패: order=%s", order_number)
        return render_template(
            "product_error.html",
            message="결제 서버 설정을 확인할 수 없습니다. 고객센터에 문의해 주세요.",
        ), 503
    try:
        payment = _approve_toss_payment(
            payment_key,
            order_number,
            int(expected_amount),
            secret_key,
        )
    except (requests.RequestException, ValueError):
        current_app.logger.error("토스 승인 결과 확인 및 복구 필요: order=%s", order_number)
        return render_template(
            "product_error.html",
            message="결제 승인 결과를 확인하지 못했습니다. 다시 결제하지 말고 관리자에게 상태 조회 및 복구를 요청해 주세요.",
        ), 502

    try:
        approved_amount = won_amount(payment.get("totalAmount"))
    except ValueError:
        approved_amount = None
    if (
        payment.get("status") != "DONE"
        or payment.get("paymentKey") != payment_key
        or payment.get("orderId") != order_number
        or approved_amount != expected_amount
    ):
        current_app.logger.error("토스 승인 응답 확인 및 복구 필요: order=%s", order_number)
        return render_template(
            "product_error.html",
            message="결제 승인 정보를 검증하지 못했습니다. 다시 결제하지 말고 관리자에게 상태 조회 및 복구를 요청해 주세요.",
        ), 502

    try:
        result = trusted_client.rpc(
            "complete_payment",
            {
                "p_order_id": order["id"],
                "p_profile_id": order["profile_id"],
                "p_payment_key": payment_key,
                "p_amount": int(expected_amount),
            },
        ).execute()
    except (APIError, httpx.HTTPError, RuntimeError):
        current_app.logger.error("토스 승인 후 RPC 복구 필요: order=%s", order_number)
        result = None
    if result is None or result.data not in ("applied", "already_applied"):
        current_app.logger.error("토스 승인 후 주문 상태 확인 및 복구 필요: order=%s", order_number)
        return render_template(
            "product_error.html",
            message="결제 승인은 확인했지만 주문 처리가 완료되지 않았습니다. 다시 결제하지 말고 관리자에게 상태 조회 및 복구를 요청해 주세요.",
        ), 502
    return redirect(url_for("main.order_complete", order_id=order["id"]))


@main.route("/order/complete/<order_id>")
@login_required
def order_complete(order_id):
    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    order_response = (
        client.table("orders")
        .select(
            "id, order_number, status, shipping_address, total_amount, shipping_fee, paid_at, payment_key"
        )
        .eq("id", order_id)
        .eq("profile_id", session["user_id"])
        .limit(1)
        .execute()
    )
    if not order_response.data:
        return render_template(
            "product_error.html",
            message="주문을 찾을 수 없습니다.",
        ), 404

    items_response = (
        client.table("order_items")
        .select("product_name, color, size, quantity, price")
        .eq("order_id", order_id)
        .execute()
    )
    order = order_response.data[0]
    order["status_label"], order["status_color"] = ORDER_STATUS_BADGES.get(
        order["status"],
        ("상태 확인 중", "secondary"),
    )
    items = [
        {
            **item,
            "unit_price_display": _format_price(item["price"]),
            "line_total_display": _format_price(item["price"] * item["quantity"]),
        }
        for item in (items_response.data or [])
    ]
    amounts = order_amounts(order, items_response.data or [])
    if amounts is None:
        current_app.logger.warning("주문 금액 표시 확인 필요: order=%s", order_id)
    cancel_token = None
    if order["status"] == "paid" and order.get("payment_key") and _toss_payment_enabled():
        cancel_token = session.get("payment_cancel_csrf")
        if not isinstance(cancel_token, str):
            cancel_token = secrets.token_urlsafe(32)
            session["payment_cancel_csrf"] = cancel_token
    return render_template(
        "order_complete.html",
        order=order,
        items=items,
        subtotal_display=_format_price(amounts[0]) if amounts else "금액 확인 필요",
        shipping_fee_display=_format_price(amounts[1]) if amounts else "금액 확인 필요",
        grand_total_display=_format_price(amounts[2]) if amounts else "금액 확인 필요",
        cancel_token=cancel_token,
    )


@main.route("/cart/<cart_id>", methods=["DELETE"])
@login_required
def delete_cart_item(cart_id):
    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    cart_result = (
        client.table("carts")
        .select("id")
        .eq("id", cart_id)
        .eq("profile_id", session["user_id"])
        .limit(1)
        .execute()
    )
    if not cart_result.data:
        return jsonify(success=False, message="장바구니 항목을 찾을 수 없습니다."), 404

    delete_result = (
        client.table("carts")
        .delete()
        .eq("id", cart_id)
        .eq("profile_id", session["user_id"])
        .select("id")
        .execute()
    )
    if not delete_result.data:
        return jsonify(success=False, message="장바구니 항목을 찾을 수 없습니다."), 404

    return jsonify(success=True)


@main.route("/cart/<cart_id>", methods=["PATCH"])
@login_required
def update_cart_item(cart_id):
    payload = request.get_json(silent=True) if request.is_json else request.form
    if not isinstance(payload, dict) and not hasattr(payload, "get"):
        return jsonify(success=False, message="요청 정보를 확인해 주세요."), 400

    raw_quantity = payload.get("quantity")
    if isinstance(raw_quantity, bool):
        quantity = None
    elif isinstance(raw_quantity, int):
        quantity = raw_quantity
    elif isinstance(raw_quantity, str) and raw_quantity.isdecimal():
        quantity = int(raw_quantity)
    else:
        quantity = None
    if quantity is None or quantity < 1:
        return jsonify(success=False, message="수량은 1개 이상이어야 합니다."), 400
    requested_option_id = payload.get("option_id")
    if requested_option_id is not None and (
        not isinstance(requested_option_id, str) or not requested_option_id.strip()
    ):
        return jsonify(success=False, message="옵션을 확인해 주세요."), 400

    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    cart_result = (
        client.table("carts")
        .select("id, product_id, option_id")
        .eq("id", cart_id)
        .eq("profile_id", session["user_id"])
        .limit(1)
        .execute()
    )
    if not cart_result.data:
        return jsonify(success=False, message="장바구니 항목을 찾을 수 없습니다."), 404

    cart_item = cart_result.data[0]
    option_id = (
        requested_option_id.strip()
        if isinstance(requested_option_id, str)
        else cart_item["option_id"]
    )
    option_result = (
        client.table("product_options")
        .select("id, product_id, color, size, stock, additional_price")
        .eq("id", option_id)
        .eq("product_id", cart_item["product_id"])
        .limit(1)
        .execute()
    )
    if not option_result.data:
        return jsonify(success=False, message="선택한 옵션을 찾을 수 없습니다."), 404

    option = option_result.data[0]
    stock = option["stock"]
    if quantity > stock:
        return (
            jsonify(
                success=False,
                message=f"재고가 부족합니다(현재 {stock}개)",
            ),
            409,
        )

    product_result = (
        client.table("products")
        .select("price, sale_price")
        .eq("id", cart_item["product_id"])
        .limit(1)
        .execute()
    )
    if not product_result.data:
        return jsonify(success=False, message="상품을 찾을 수 없습니다."), 404

    product = product_result.data[0]
    unit_price = _unit_price(product, option)
    subtotal = unit_price * quantity
    target_result = None
    if option_id != cart_item["option_id"]:
        target_result = (
            client.table("carts")
            .select("id")
            .eq("profile_id", session["user_id"])
            .eq("option_id", option_id)
            .neq("id", cart_id)
            .limit(1)
            .execute()
        )

    if target_result and target_result.data:
        target_cart_id = target_result.data[0]["id"]
        update_result = (
            client.table("carts")
            .update({"quantity": quantity})
            .eq("id", target_cart_id)
            .eq("profile_id", session["user_id"])
            .select("id")
            .execute()
        )
        if not update_result.data:
            return jsonify(success=False, message="장바구니 항목을 찾을 수 없습니다."), 404
        delete_result = (
            client.table("carts")
            .delete()
            .eq("id", cart_id)
            .eq("profile_id", session["user_id"])
            .select("id")
            .execute()
        )
        if not delete_result.data:
            return jsonify(success=False, message="옵션 변경을 완료하지 못했습니다."), 409
        result_cart_id = target_cart_id
        replaced_cart_id = cart_id
    else:
        changes: dict[str, int | str] = {"quantity": quantity}
        if option_id != cart_item["option_id"]:
            changes["option_id"] = option_id
        update_result = (
            client.table("carts")
            .update(changes)
            .eq("id", cart_id)
            .eq("profile_id", session["user_id"])
            .select("id")
            .execute()
        )
        if not update_result.data:
            return jsonify(success=False, message="장바구니 항목을 찾을 수 없습니다."), 404
        result_cart_id = cart_id
        replaced_cart_id = None

    return jsonify(
        success=True,
        cart_id=result_cart_id,
        replaced_cart_id=replaced_cart_id,
        option_id=option["id"],
        color=option["color"],
        size=option["size"],
        stock=stock,
        quantity=quantity,
        subtotal=subtotal,
    )


def _increase_cart_quantity(client, profile_id, product_id, option_id, quantity, stock):
    try:
        for _ in range(3):
            existing_result = (
                client.table("carts")
                .select("id, quantity")
                .eq("profile_id", profile_id)
                .eq("option_id", option_id)
                .limit(1)
                .execute()
            )
            existing = existing_result.data[0] if existing_result.data else None
            accumulated = quantity + (existing["quantity"] if existing else 0)
            if accumulated > stock:
                return "stock_insufficient"

            if existing:
                result = (
                    client.table("carts")
                    .update({"product_id": product_id, "quantity": accumulated})
                    .eq("id", existing["id"])
                    .eq("profile_id", profile_id)
                    .eq("option_id", option_id)
                    .eq("quantity", existing["quantity"])
                    .select("id")
                    .execute()
                )
                if result.data:
                    return "cart_added"
            else:
                try:
                    result = (
                        client.table("carts")
                        .insert({
                            "profile_id": profile_id,
                            "product_id": product_id,
                            "option_id": option_id,
                            "quantity": quantity,
                        })
                        .execute()
                    )
                except APIError as exc:
                    if exc.code == "23505" and "unique_cart_item" in exc.message:
                        continue
                    raise
                if result.data:
                    return "cart_added"
                current_app.logger.error("장바구니 추가 결과를 확인할 수 없습니다.")
                return "cart_failed"
        return "cart_changed"
    except (APIError, httpx.HTTPError):
        current_app.logger.exception("장바구니 저장에 실패했습니다.")
        return "cart_failed"


@main.route("/cart/add", methods=["POST"])
@login_required
def add_cart_item():
    payload = request.get_json(silent=True) if request.is_json else request.form
    if not isinstance(payload, dict) and not hasattr(payload, "get"):
        return jsonify(success=False, message="요청 정보를 확인해 주세요."), 400

    option_id = payload.get("option_id")
    raw_quantity = payload.get("quantity")
    if isinstance(raw_quantity, bool):
        quantity = None
    elif isinstance(raw_quantity, int):
        quantity = raw_quantity
    elif isinstance(raw_quantity, str) and raw_quantity.isdecimal():
        quantity = int(raw_quantity)
    else:
        quantity = None

    if not isinstance(option_id, str) or not option_id.strip():
        return jsonify(success=False, message="옵션을 확인해 주세요."), 400
    if quantity is None or quantity < 1:
        return jsonify(success=False, message="수량을 확인해 주세요."), 400

    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    option_result = (
        client.table("product_options")
        .select("id, product_id, stock")
        .eq("id", option_id.strip())
        .limit(1)
        .execute()
    )
    if not option_result.data:
        return jsonify(success=False, message="선택한 옵션을 찾을 수 없습니다."), 404

    option = option_result.data[0]
    stock = option["stock"]
    outcome = _increase_cart_quantity(
        client, session["user_id"], option["product_id"], option["id"], quantity, stock
    )
    if outcome == "stock_insufficient":
        return (
            jsonify(
                success=False,
                message=f"재고가 부족합니다(현재 {stock}개)",
            ),
            409,
        )

    if outcome == "cart_changed":
        return jsonify(success=False, message="장바구니를 변경하지 못했습니다. 다시 시도해 주세요."), 409
    if outcome == "cart_failed":
        return jsonify(success=False, message="장바구니 저장 결과를 확인하지 못했습니다. 장바구니를 확인해 주세요."), 503
    return jsonify(success=True, message="장바구니에 담겼습니다")


@main.route("/products/<product_id>/cart", methods=["POST"])
@login_required
def add_to_cart(product_id):
    option_id = request.form.get("option_id", "").strip()
    quantity = request.form.get("quantity", type=int)
    if not option_id or quantity is None or not 1 <= quantity <= 10:
        return redirect(
            url_for(
                "main.product_detail",
                product_id=product_id,
                notice="invalid_selection",
            )
        )

    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    product_result = (
        client.table("products")
        .select("id")
        .eq("id", product_id)
        .eq("is_active", True)
        .limit(1)
        .execute()
    )
    if not product_result.data:
        return render_template(
            "product_error.html", message="상품을 찾을 수 없습니다."
        ), 404

    option_result = (
        client.table("product_options")
        .select("id, stock")
        .eq("id", option_id)
        .eq("product_id", product_id)
        .limit(1)
        .execute()
    )
    if not option_result.data:
        return redirect(
            url_for(
                "main.product_detail",
                product_id=product_id,
                notice="option_unavailable",
            )
        )
    outcome = _increase_cart_quantity(
        client, session["user_id"], product_id, option_id, quantity,
        option_result.data[0]["stock"],
    )
    return redirect(
        url_for("main.product_detail", product_id=product_id, notice=outcome)
    )
import os
import re
import uuid
from datetime import datetime, timezone

import httpx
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

from app.routes.auth import get_authenticated_supabase_client, login_required

main = Blueprint("main", __name__)


def _public_supabase_client():
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_key = os.getenv("SUPABASE_PUBLISHABLE_KEY")
    if not supabase_url or not supabase_key:
        raise RuntimeError("Supabase 상품 조회 환경 변수가 설정되지 않았습니다.")
    return create_client(supabase_url, supabase_key)


def _trusted_supabase_client():
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_secret_key = os.getenv("SUPABASE_SECRET_KEY")
    if not supabase_url or not supabase_secret_key:
        raise RuntimeError("Supabase 신뢰된 서버 환경 변수가 설정되지 않았습니다.")
    return create_client(supabase_url, supabase_secret_key)


def _dummy_payment_enabled():
    return (
        current_app.testing
        or current_app.debug
        or os.getenv("DUMMY_PAYMENT_ENABLED", "").lower() == "true"
    )


def _format_price(price):
    return "{:,}원".format(price)


def _unit_price(product, option):
    base_price = (
        product["price"] if product["sale_price"] is None else product["sale_price"]
    )
    return base_price + (option.get("additional_price") or 0)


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

    dummy_payment_enabled = _dummy_payment_enabled()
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
        dummy_payment_enabled=dummy_payment_enabled,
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
            dummy_payment_enabled=_dummy_payment_enabled(),
        ), validation_status

    if not _dummy_payment_enabled():
        message = "더미 결제는 개발 및 테스트 환경에서만 사용할 수 있습니다."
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
            dummy_payment_enabled=False,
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
                dummy_payment_enabled=True,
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
            trusted_client.table("orders")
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
            trusted_client.table("order_items")
            .select("id, order_id, product_id, option_id, quantity")
            .eq("order_id", order_id)
            .execute()
        )
        if len(order_items_response.data or []) != len(order_items):
            return order_failure("주문 상품을 확인할 수 없습니다.", 409)

        subtotal = 0
        stock_requirements = {}
        for order_item in order_items_response.data:
            quantity = order_item["quantity"]
            if (
                isinstance(quantity, bool)
                or not isinstance(quantity, int)
                or quantity < 1
            ):
                return order_failure("주문 수량을 확인할 수 없습니다.", 409)

            product_response = (
                trusted_client.table("products")
                .select("price, sale_price")
                .eq("id", order_item["product_id"])
                .limit(1)
                .execute()
            )
            option_response = (
                trusted_client.table("product_options")
                .select("id, product_id, stock, additional_price")
                .eq("id", order_item["option_id"])
                .eq("product_id", order_item["product_id"])
                .limit(1)
                .execute()
            )
            if not product_response.data or not option_response.data:
                return order_failure("주문 상품 또는 옵션을 확인할 수 없습니다.", 409)

            product = product_response.data[0]
            option = option_response.data[0]
            stock_requirements.setdefault(
                option["id"],
                {"stock": option["stock"], "quantity": 0},
            )
            stock_requirements[option["id"]]["quantity"] += quantity
            subtotal += _unit_price(product, option) * quantity

        for stock_requirement in stock_requirements.values():
            if stock_requirement["quantity"] > stock_requirement["stock"]:
                return order_failure(
                    f"재고가 부족합니다(현재 {stock_requirement['stock']}개)",
                    409,
                )

        for option_id, stock_requirement in stock_requirements.items():
            stock_response = (
                trusted_client.table("product_options")
                .update(
                    {
                        "stock": stock_requirement["stock"]
                        - stock_requirement["quantity"]
                    }
                )
                .eq("id", option_id)
                .eq("stock", stock_requirement["stock"])
                .gte("stock", stock_requirement["quantity"])
                .select("id")
                .execute()
            )
            if len(stock_response.data or []) != 1:
                return order_failure(
                    "재고가 변경되어 주문을 완료하지 못했습니다. 일부 변경은 자동 취소되지 않습니다.",
                    409,
                )

        shipping_fee = 3000 if subtotal < 50000 else 0
        amount_response = (
            trusted_client.table("orders")
            .update(
                {
                    "total_amount": subtotal,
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
            return order_failure(
                "주문 금액을 저장하지 못했습니다. 일부 변경은 자동 취소되지 않습니다.",
                409,
            )

        for item in checkout_data["items"]:
            cart_delete_response = (
                trusted_client.table("carts")
                .delete()
                .eq("id", item["cart_id"])
                .eq("profile_id", session["user_id"])
                .select("id")
                .execute()
            )
            if len(cart_delete_response.data or []) != 1:
                return order_failure(
                    "장바구니 정리에 실패했습니다. 일부 변경은 자동 취소되지 않습니다.",
                    409,
                )

        paid_response = (
            trusted_client.table("orders")
            .update(
                {
                    "status": "paid",
                    "paid_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            .eq("id", order_id)
            .eq("profile_id", session["user_id"])
            .eq("status", "pending")
            .select("id")
            .execute()
        )
        if len(paid_response.data or []) != 1:
            return order_failure(
                "결제 완료 상태를 저장하지 못했습니다. 일부 변경은 자동 취소되지 않습니다.",
                409,
            )
    except (APIError, httpx.HTTPError, RuntimeError):
        current_app.logger.exception("주문 최종 처리 실패")
        return order_failure(
            "주문 처리 요청이 실패했습니다. 일부 변경은 자동 취소되지 않습니다.",
            502,
        )

    return redirect(url_for("main.order_complete", order_id=order_id))


@main.route("/order/complete/<order_id>")
@login_required
def order_complete(order_id):
    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    order_response = (
        client.table("orders")
        .select(
            "id, order_number, status, shipping_address, total_amount, shipping_fee, paid_at"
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
    status_badges = {
        "pending": ("결제대기", "secondary"),
        "paid": ("결제완료", "primary"),
        "preparing": ("상품준비중", "primary"),
        "shipped": ("배송중", "info"),
        "delivered": ("배송완료", "success"),
        "refund_requested": ("환불신청됨", "warning"),
        "refunded": ("환불완료", "warning"),
        "cancelled": ("주문취소", "secondary"),
    }
    order["status_label"], order["status_color"] = status_badges.get(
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
    return render_template(
        "order_complete.html",
        order=order,
        items=items,
        subtotal_display=_format_price(order["total_amount"]),
        shipping_fee_display=_format_price(order["shipping_fee"]),
        grand_total_display=_format_price(
            order["total_amount"] + order["shipping_fee"]
        ),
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
    existing_result = (
        client.table("carts")
        .select("quantity")
        .eq("profile_id", session["user_id"])
        .eq("option_id", option["id"])
        .limit(1)
        .execute()
    )
    existing_quantity = (
        existing_result.data[0]["quantity"] if existing_result.data else 0
    )
    accumulated_quantity = existing_quantity + quantity
    if accumulated_quantity > stock:
        return (
            jsonify(
                success=False,
                message=f"재고가 부족합니다(현재 {stock}개)",
            ),
            409,
        )

    client.table("carts").upsert(
        {
            "profile_id": session["user_id"],
            "product_id": option["product_id"],
            "option_id": option["id"],
            "quantity": accumulated_quantity,
        },
        on_conflict="profile_id,option_id",
    ).execute()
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
    if quantity > option_result.data[0]["stock"]:
        return redirect(
            url_for(
                "main.product_detail",
                product_id=product_id,
                notice="stock_insufficient",
            )
        )

    client.table("carts").insert(
        {
            "profile_id": session["user_id"],
            "product_id": product_id,
            "option_id": option_id,
            "quantity": quantity,
        }
    ).execute()
    return redirect(
        url_for("main.product_detail", product_id=product_id, notice="cart_added")
    )
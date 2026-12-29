import os

from flask import (
    Blueprint,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from supabase import create_client

from app.routes.auth import get_authenticated_supabase_client, login_required

main = Blueprint("main", __name__)


def _public_supabase_client():
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_key = os.getenv("SUPABASE_PUBLISHABLE_KEY")
    if not supabase_url or not supabase_key:
        raise RuntimeError("Supabase 상품 조회 환경 변수가 설정되지 않았습니다.")
    return create_client(supabase_url, supabase_key)


def _format_price(price):
    return "{:,}원".format(price)


def _product_for_display(product):
    sale_price = product.get("sale_price")
    selling_price = product["price"] if sale_price is None else sale_price
    return {
        **product,
        "price_display": _format_price(product["price"]),
        "sale_price_display": _format_price(selling_price),
        "has_discount": sale_price is not None,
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
            "product_options!cart_option_product_fk(color, size)"
        )
        .eq("profile_id", session["user_id"])
        .order("created_at", desc=True)
        .execute()
    )
    items = []
    total_price = 0
    for item in response.data or []:
        product = item["products"]
        option = item["product_options"]
        unit_price = (
            product["price"]
            if product["sale_price"] is None
            else product["sale_price"]
        )
        line_total = unit_price * item["quantity"]
        total_price += line_total
        items.append(
            {
                **item,
                "product_name": product["name"],
                "thumbnail_url": product["thumbnail_url"],
                "color": option["color"],
                "size": option["size"],
                "unit_price_display": _format_price(unit_price),
                "line_total_display": _format_price(line_total),
            }
        )

    return render_template(
        "cart.html",
        items=items,
        total_price_display=_format_price(total_price),
    )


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
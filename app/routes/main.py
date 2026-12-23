import os

from flask import Blueprint, current_app, render_template
from supabase import create_client

main = Blueprint("main", __name__)


@main.route("/")
def home():
    """쇼핑몰 메인 페이지를 보여줍니다."""
    products = []
    try:
        supabase_url = os.getenv("SUPABASE_URL")
        supabase_key = os.getenv("SUPABASE_PUBLISHABLE_KEY")
        if not supabase_url or not supabase_key:
            raise ValueError("Supabase 환경 변수가 설정되지 않았습니다.")

        response = (
            create_client(supabase_url, supabase_key)
            .table("products")
            .select("name, price, thumbnail_url")
            .eq("is_active", True)
            .eq("is_featured", True)
            .limit(4)
            .execute()
        )
        products = [
            {
                "name": product["name"],
                "price": "{:,}원".format(product["price"]),
                "thumbnail_url": product["thumbnail_url"],
            }
            for product in (response.data or [])[:4]
        ]
    except Exception:
        current_app.logger.exception("상품 정보를 불러오지 못했습니다.")

    return render_template("index.html", products=products)

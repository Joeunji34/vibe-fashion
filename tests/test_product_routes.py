import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import create_app


class FakeSupabaseQuery:
    def __init__(self, client, table_name):
        self.client = client
        self.table_name = table_name
        self.filters = {}
        self.inserted_data = None

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def order(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def insert(self, data):
        self.inserted_data = data
        return self

    def execute(self):
        if self.table_name == "carts" and self.inserted_data is not None:
            self.client.inserted_cart_items.append(self.inserted_data)
            return SimpleNamespace(data=[self.inserted_data])

        rows = self.client.tables.get(self.table_name, [])
        filtered_rows = [
            row
            for row in rows
            if all(row.get(column) == value for column, value in self.filters.items())
        ]
        return SimpleNamespace(data=filtered_rows)


class FakeSupabaseClient:
    def __init__(self, tables):
        self.tables = tables
        self.inserted_cart_items = []

    def table(self, table_name):
        return FakeSupabaseQuery(self, table_name)


class ProductRoutesTestCase(unittest.TestCase):
    def setUp(self):
        self.session_dir = tempfile.TemporaryDirectory()
        self.environment = patch.dict(
            os.environ,
            {
                "FLASK_SECRET_KEY": "test-secret-key",
                "SESSION_FILE_DIR": self.session_dir.name,
                "SUPABASE_URL": "https://project.example",
                "SUPABASE_PUBLISHABLE_KEY": "test-publishable-key",
            },
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.addCleanup(self.session_dir.cleanup)
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()
        self.product_id = "product-123"
        self.products = [
            {
                "id": self.product_id,
                "name": "테스트 상품",
                "description": "상품 설명",
                "price": 12000,
                "sale_price": 0,
                "thumbnail_url": "https://example.com/product.jpg",
                "is_active": True,
                "is_featured": True,
            },
            {
                "id": "product-456",
                "name": "정가 상품",
                "price": 9000,
                "sale_price": None,
                "thumbnail_url": None,
                "is_active": True,
            },
        ]
        self.options = [
            {
                "id": "option-red-s",
                "product_id": self.product_id,
                "color": "레드",
                "size": "S",
                "stock": 0,
            },
            {
                "id": "option-red-m",
                "product_id": self.product_id,
                "color": "레드",
                "size": "M",
                "stock": 3,
            },
            {
                "id": "option-blue-m",
                "product_id": self.product_id,
                "color": "블루",
                "size": "M",
                "stock": 1,
            },
        ]
        self.supabase = FakeSupabaseClient(
            {"products": self.products, "product_options": self.options}
        )

    def test_product_detail_displays_zero_sale_price_and_distinct_colors(self):
        with patch("app.routes.main.create_client", return_value=self.supabase):
            response = self.client.get(f"/products/{self.product_id}")

        self.assertEqual(response.status_code, 200)
        self.assertIn("12,000원".encode(), response.data)
        self.assertIn("0원".encode(), response.data)
        self.assertEqual(response.data.count('value="레드"'.encode()), 1)
        self.assertEqual(response.data.count('value="블루"'.encode()), 1)
        self.assertIn("레드".encode(), response.data)
        self.assertIn("블루".encode(), response.data)

    def test_color_options_return_each_size_with_its_own_stock(self):
        with patch("app.routes.main.create_client", return_value=self.supabase):
            response = self.client.get(
                f"/products/{self.product_id}/options?color=%EB%A0%88%EB%93%9C"
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json()["options"],
            [
                {"id": "option-red-s", "size": "S", "stock": 0},
                {"id": "option-red-m", "size": "M", "stock": 3},
            ],
        )

    def test_product_list_uses_regular_price_when_sale_price_is_null(self):
        with patch("app.routes.main.create_client", return_value=self.supabase):
            response = self.client.get("/products")

        self.assertEqual(response.status_code, 200)
        self.assertIn("12,000원".encode(), response.data)
        self.assertIn("0원".encode(), response.data)
        self.assertIn("9,000원".encode(), response.data)

    def test_homepage_keeps_product_detail_links_without_cart_entry(self):
        with patch("app.routes.main.create_client", return_value=self.supabase):
            response = self.client.get("/")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("옵션 선택 후 장바구니 담기".encode(), response.data)
        self.assertIn(
            f"/products/{self.product_id}".encode(), response.data
        )
        self.assertIn('href="/cart"'.encode(), response.data)

    def test_cart_page_lists_user_cart_with_sale_price(self):
        self.supabase.tables["carts"] = [
            {
                "id": "cart-item-1",
                "profile_id": "user-123",
                "product_id": self.product_id,
                "option_id": "option-red-m",
                "quantity": 2,
                "products": {
                    "name": "테스트 상품",
                    "thumbnail_url": None,
                    "price": 12000,
                    "sale_price": 0,
                },
                "product_options": {"color": "레드", "size": "M"},
            }
        ]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ):
            response = self.client.get("/cart")

        self.assertEqual(response.status_code, 200)
        self.assertIn("테스트 상품".encode(), response.data)
        self.assertIn("레드 / M".encode(), response.data)
        self.assertIn("0원".encode(), response.data)

    def test_add_to_cart_uses_authenticated_client_and_validates_stock(self):
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ) as authenticated_client:
            response = self.client.post(
                f"/products/{self.product_id}/cart",
                data={"option_id": "option-red-m", "quantity": "2"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertIn("notice=cart_added", response.headers["Location"])
        self.assertEqual(
            self.supabase.inserted_cart_items,
            [
                {
                    "profile_id": "user-123",
                    "product_id": self.product_id,
                    "option_id": "option-red-m",
                    "quantity": 2,
                }
            ],
        )
        authenticated_client.assert_called_once()

    def test_add_to_cart_rejects_quantity_above_stock(self):
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ):
            response = self.client.post(
                f"/products/{self.product_id}/cart",
                data={"option_id": "option-red-m", "quantity": "4"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertIn("notice=stock_insufficient", response.headers["Location"])
        self.assertEqual(self.supabase.inserted_cart_items, [])


if __name__ == "__main__":
    unittest.main()

import os
import re
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import requests
from postgrest.exceptions import APIError

from app import create_app
class FakeSupabaseQuery:
    def __init__(self, client, table_name):
        self.client = client
        self.table_name = table_name
        self.filters = {}
        self.greater_than_or_equal_filters = {}
        self.not_equal_filters = {}
        self.inserted_data = None
        self.upserted_data = None
        self.upsert_options = None
        self.updated_data = None
        self.delete_requested = False

    def select(self, *_args, **_kwargs):
        return self

    def eq(self, column, value):
        self.filters[column] = value
        return self

    def is_(self, column, value):
        if value != "null":
            raise ValueError("지원하지 않는 필터입니다.")
        self.filters[column] = None
        return self

    def neq(self, column, value):
        self.not_equal_filters[column] = value
        return self

    def gte(self, column, value):
        self.greater_than_or_equal_filters[column] = value
        return self

    def order(self, *_args, **_kwargs):
        return self

    def limit(self, *_args, **_kwargs):
        return self

    def insert(self, data):
        self.inserted_data = data
        return self

    def upsert(self, data, **options):
        self.upserted_data = data
        self.upsert_options = options
        return self

    def update(self, data):
        self.updated_data = data
        return self

    def delete(self):
        self.delete_requested = True
        return self

    def execute(self):
        if self.inserted_data is not None:
            operation = "insert"
        elif self.updated_data is not None:
            operation = "update"
        elif self.delete_requested:
            operation = "delete"
        else:
            operation = "select"
        self.client.operation_log.append((operation, self.table_name))

        if self.table_name == "carts" and self.inserted_data is not None:
            carts = self.client.tables.setdefault("carts", [])
            if any(
                row["profile_id"] == self.inserted_data["profile_id"]
                and row["option_id"] == self.inserted_data["option_id"]
                for row in carts
            ):
                raise APIError({
                    "message": 'duplicate key value violates unique constraint "unique_cart_item"',
                    "code": "23505", "details": None, "hint": None,
                })
            self.client.inserted_cart_items.append(self.inserted_data)
            inserted = {"id": f"cart-{len(carts) + 1}", **self.inserted_data}
            carts.append(inserted)
            return SimpleNamespace(data=[inserted])

        if self.inserted_data is not None:
            requested_rows = (
                self.inserted_data
                if isinstance(self.inserted_data, list)
                else [self.inserted_data]
            )
            table_rows = self.client.tables.setdefault(self.table_name, [])
            inserted_rows = []
            payloads = self.client.insert_payloads.setdefault(self.table_name, [])
            for requested_row in requested_rows:
                payloads.append(dict(requested_row))
                inserted_row = dict(requested_row)
                if self.table_name == "orders":
                    inserted_row.setdefault("id", f"order-{len(table_rows) + 1}")
                    inserted_row.setdefault("status", "pending")
                    inserted_row.setdefault("total_amount", 0)
                    inserted_row.setdefault("shipping_fee", 0)
                elif self.table_name == "order_items":
                    inserted_row.setdefault("id", f"order-item-{len(table_rows) + 1}")
                table_rows.append(inserted_row)
                inserted_rows.append(inserted_row)
            return SimpleNamespace(data=inserted_rows)

        rows = self.client.tables.get(self.table_name, [])
        filtered_rows = [
            row
            for row in rows
            if all(row.get(column) == value for column, value in self.filters.items())
            and all(
                row.get(column) != value
                for column, value in self.not_equal_filters.items()
            )
            and all(
                row.get(column) is not None and row.get(column) >= value
                for column, value in self.greater_than_or_equal_filters.items()
            )
        ]
        if self.updated_data is not None and self.table_name == "product_options":
            if self.client.fail_stock_updates:
                return SimpleNamespace(data=[])
        if self.updated_data is not None:
            for row in filtered_rows:
                row.update(self.updated_data)
            return SimpleNamespace(data=[{"id": row["id"]} for row in filtered_rows])
        if self.delete_requested:
            for row in filtered_rows:
                rows.remove(row)
            return SimpleNamespace(data=[{"id": row["id"]} for row in filtered_rows])
        if self.table_name == "carts" and self.upserted_data is not None:
            self.client.upserted_cart_items.append(
                (self.upserted_data, self.upsert_options)
            )
            carts = self.client.tables.setdefault("carts", [])
            existing_cart = next(
                (
                    row
                    for row in carts
                    if row.get("profile_id") == self.upserted_data["profile_id"]
                    and row.get("option_id") == self.upserted_data["option_id"]
                ),
                None,
            )
            if existing_cart is None:
                carts.append(self.upserted_data)
            else:
                existing_cart.update(self.upserted_data)
            return SimpleNamespace(data=[self.upserted_data])
        return SimpleNamespace(data=filtered_rows)


class FakeSupabaseClient:
    def __init__(self, tables):
        self.tables = tables
        self.inserted_cart_items = []
        self.upserted_cart_items = []
        self.insert_payloads = {}
        self.operation_log = []
        self.fail_stock_updates = False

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
                "SITE_URL": "",
                "SUPABASE_URL": "https://project.example",
                "SUPABASE_PUBLISHABLE_KEY": "test-publishable-key",
                "DUMMY_PAYMENT_ENABLED": "",
                "TOSS_CLIENT_KEY": "",
                "TOSS_SECRET_KEY": "",
                "TOSSPAYMENTS_CLIENT_KEY": "",
                "TOSSPAYMENTS_SECRET_KEY": "",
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
                "additional_price": 0,
            },
            {
                "id": "option-red-m",
                "product_id": self.product_id,
                "color": "레드",
                "size": "M",
                "stock": 3,
                "additional_price": 0,
            },
            {
                "id": "option-blue-m",
                "product_id": self.product_id,
                "color": "블루",
                "size": "M",
                "stock": 1,
                "additional_price": 0,
            },
        ]
        self.supabase = FakeSupabaseClient(
            {"products": self.products, "product_options": self.options}
        )

    def _checkout_cart_row(
        self,
        stock=3,
        price=19900,
        sale_price=None,
        quantity=1,
        product_name="테스트 상품",
        additional_price=0,
    ):
        return {
            "id": "cart-item-1",
            "profile_id": "user-123",
            "product_id": self.product_id,
            "option_id": "option-red-m",
            "quantity": quantity,
            "products": {
                "name": product_name,
                "thumbnail_url": None,
                "price": price,
                "sale_price": sale_price,
            },
            "product_options": {
                "color": "레드",
                "size": "M",
                "stock": stock,
                "additional_price": additional_price,
            },
        }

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
                "product_options": {"color": "레드", "size": "M", "stock": 3},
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
        self.assertNotIn("레드 / M".encode(), response.data)
        self.assertNotIn('data-line-total-display'.encode(), response.data)
        self.assertIn('data-line-total="0"'.encode(), response.data)
        self.assertIn('type="number"'.encode(), response.data)
        self.assertIn('min="1"'.encode(), response.data)
        self.assertIn('value="2"'.encode(), response.data)
        self.assertIn('data-cart-color'.encode(), response.data)
        self.assertIn('data-cart-size'.encode(), response.data)
        self.assertIn("변경 저장".encode(), response.data)
        self.assertIn('data-quantity-step="-1"'.encode(), response.data)
        self.assertIn('data-quantity-step="1"'.encode(), response.data)
        self.assertIn('data-checkout-url="/order/checkout"'.encode(), response.data)
        self.assertIn(
            "이 상품을 장바구니에서 삭제하시겠습니까?".encode(), response.data
        )
        self.assertIn('data-cart-delete'.encode(), response.data)

    def test_cart_disables_checkout_and_quantity_steps_for_sold_out_items(self):
        self.supabase.tables["carts"] = [
            {
                "id": "cart-item-1",
                "profile_id": "user-123",
                "product_id": self.product_id,
                "option_id": "option-red-m",
                "quantity": 1,
                "products": {
                    "name": "테스트 상품",
                    "thumbnail_url": None,
                    "price": 12000,
                    "sale_price": 0,
                },
                "product_options": {
                    "color": "레드",
                    "size": "M",
                    "stock": 0,
                },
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
        html = response.get_data(as_text=True)
        self.assertIn("품절됨", html)
        self.assertIn("품절된 상품이 있어 주문할 수 없습니다.", html)
        self.assertRegex(
            html,
            re.compile(r'<button[^>]*data-quantity-step="-1"[^>]*disabled'),
        )
        self.assertRegex(
            html,
            re.compile(r'<button[^>]*id="cart-checkout"[^>]*disabled'),
        )

    def test_cart_shipping_is_free_at_exactly_fifty_thousand_won(self):
        self.supabase.tables["carts"] = [
            {
                "id": "cart-item-1",
                "profile_id": "user-123",
                "product_id": self.product_id,
                "option_id": "option-red-m",
                "quantity": 5,
                "products": {
                    "name": "정가 상품",
                    "thumbnail_url": None,
                    "price": 10000,
                    "sale_price": None,
                },
                "product_options": {
                    "color": "레드",
                    "size": "M",
                    "stock": 5,
                },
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
        self.assertIn("50,000원".encode(), response.data)
        self.assertIn(">무료</span>".encode(), response.data)

    def test_checkout_requires_login(self):
        response = self.client.get("/order/checkout")

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].startswith("/auth/login"))

    def test_checkout_redirects_when_cart_is_empty(self):
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ):
            response = self.client.get("/order/checkout")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/cart")

    def test_checkout_redirects_when_any_cart_item_is_sold_out(self):
        self.supabase.tables["carts"] = [self._checkout_cart_row(stock=0)]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ):
            response = self.client.get("/order/checkout")

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/cart")

    def test_checkout_displays_read_only_items_and_shipping_summary(self):
        self.supabase.tables["carts"] = [
            self._checkout_cart_row(quantity=2, product_name="베이직 크롭 티셔츠")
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
            response = self.client.get("/order/checkout")

        self.assertEqual(response.status_code, 200)
        self.assertIn("베이직 크롭 티셔츠".encode(), response.data)
        self.assertIn("레드 / M · 2개".encode(), response.data)
        self.assertIn("19,900원".encode(), response.data)
        self.assertIn("3,000원".encode(), response.data)
        self.assertIn("42,800원".encode(), response.data)
        self.assertIn('pattern="010-[0-9]{4}-[0-9]{4}"'.encode(), response.data)
        self.assertIn('minlength="5"'.encode(), response.data)
        self.assertIn('id="address-search"'.encode(), response.data)
        self.assertIn("postcode.v2.js".encode(), response.data)
        self.assertNotIn("data-cart-item-update".encode(), response.data)

    def test_checkout_rejects_invalid_phone_and_short_address(self):
        self.supabase.tables["carts"] = [self._checkout_cart_row()]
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
                "/order/create",
                data={
                    "recipient_name": "홍길동",
                    "phone_number": "010-123-456",
                    "address": "서울",
                    "memo": "",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("휴대폰 번호를 010-0000-0000 형식으로 입력해 주세요.".encode(), response.data)
        self.assertIn("배송 주소를 5자 이상 입력해 주세요.".encode(), response.data)
        self.assertNotIn("orders", self.supabase.insert_payloads)
        self.assertNotIn("order_items", self.supabase.insert_payloads)

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_order_create_records_pending_order_with_current_price(self):
        self.supabase.tables["carts"] = [
            self._checkout_cart_row(
                quantity=2,
                sale_price=14900,
                additional_price=2500,
            )
        ]
        self.products[0]["sale_price"] = 14900
        self.options[1]["additional_price"] = 2500
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ) as authenticated_client, patch(
            "app.routes.main._trusted_supabase_client",
            return_value=self.supabase,
        ) as trusted_client:
            response = self.client.post(
                "/order/create",
                data={
                    "recipient_name": "홍길동",
                    "phone_number": "010-1234-5678",
                    "postcode": "06236",
                    "address": "서울시 강남구",
                    "address_detail": "테헤란로 123 10층",
                    "memo": "문 앞에 놓아 주세요.",
                },
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/payment/checkout/order-1")
        order_payload = self.supabase.insert_payloads["orders"][0]
        self.assertEqual(
            set(order_payload),
            {
                "profile_id",
                "order_number",
                "status",
                "shipping_address",
                "recipient_name",
                "recipient_phone",
            },
        )
        self.assertEqual(order_payload["profile_id"], "user-123")
        self.assertEqual(
            order_payload["shipping_address"],
            "(06236) 서울시 강남구 테헤란로 123 10층",
        )
        self.assertEqual(order_payload["recipient_name"], "홍길동")
        self.assertEqual(order_payload["recipient_phone"], "010-1234-5678")
        self.assertRegex(order_payload["order_number"], r"^VF-[0-9A-F]{32}$")
        self.assertEqual(
            self.supabase.insert_payloads["order_items"],
            [
                {
                    "order_id": "order-1",
                    "product_id": self.product_id,
                    "option_id": "option-red-m",
                    "product_name": "테스트 상품",
                    "color": "레드",
                    "size": "M",
                    "quantity": 2,
                    "price": 17400,
                }
            ],
        )
        self.assertEqual(
            self.supabase.operation_log,
            [
                ("select", "carts"),
                ("insert", "orders"),
                ("insert", "order_items"),
                ("select", "orders"),
                ("select", "order_items"),
                ("select", "products"),
                ("select", "product_options"),
                ("update", "orders"),
            ],
        )
        authenticated_client.assert_called_once()
        trusted_client.assert_called_once()
        self.assertEqual(self.options[1]["stock"], 3)
        self.assertEqual(
            self.supabase.tables["orders"][0]["total_amount"],
            37800,
        )
        self.assertEqual(self.supabase.tables["orders"][0]["shipping_fee"], 3000)
        self.assertEqual(self.supabase.tables["orders"][0]["status"], "pending")
        self.assertEqual(len(self.supabase.tables["carts"]), 1)

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_order_create_revalidates_current_stock_before_deducting(self):
        self.supabase.tables["carts"] = [self._checkout_cart_row(quantity=2)]
        self.products[0]["price"] = 19900
        self.products[0]["sale_price"] = None
        self.options[1]["stock"] = 1
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client",
            return_value=self.supabase,
        ):
            response = self.client.post(
                "/order/create",
                data={
                    "recipient_name": "홍길동",
                    "phone_number": "010-1234-5678",
                    "address": "서울시 강남구",
                },
            )

        self.assertEqual(response.status_code, 409)
        self.assertIn("재고가 부족합니다(현재 1개)".encode(), response.data)
        self.assertEqual(self.options[1]["stock"], 1)
        self.assertEqual(self.supabase.tables["orders"][0]["status"], "pending")
        self.assertEqual(self.supabase.tables["carts"][0]["id"], "cart-item-1")
        self.assertNotIn(("update", "product_options"), self.supabase.operation_log)

    def test_order_complete_does_not_expose_another_users_order(self):
        self.supabase.tables["orders"] = [
            {
                "id": "other-order",
                "profile_id": "another-user",
                "status": "paid",
                "order_number": "VF-OTHER",
                "total_amount": 1000,
                "shipping_fee": 0,
                "paid_at": "2025-01-01T00:00:00+00:00",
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
            response = self.client.get("/order/complete/other-order")

        self.assertEqual(response.status_code, 404)
        self.assertIn("주문을 찾을 수 없습니다.".encode(), response.data)

    def test_order_complete_maps_each_status_to_its_badge(self):
        status_badges = [
            ("pending", "결제대기", "secondary"),
            ("paid", "결제완료", "primary"),
            ("preparing", "상품준비중", "primary"),
            ("shipped", "배송중", "info"),
            ("delivered", "배송완료", "success"),
            ("refund_requested", "환불신청 검토중", "warning"),
            ("refunded", "환불완료", "warning"),
            ("cancelled", "주문취소", "danger"),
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
            for status, label, color in status_badges:
                self.supabase.tables["orders"] = [
                    {
                        "id": "order-status",
                        "profile_id": "user-123",
                        "order_number": "VF-STATUS",
                        "status": status,
                        "shipping_address": "서울시 강남구",
                        "total_amount": 10000,
                        "shipping_fee": 3000,
                        "paid_at": None,
                    }
                ]
                response = self.client.get("/order/complete/order-status")

                self.assertEqual(response.status_code, 200)
                self.assertIn(f"text-bg-{color}".encode(), response.data)
                self.assertIn(label.encode(), response.data)
                self.assertEqual(
                    "상품 준비가 시작되면 마이페이지에서 배송 상태를 확인하실 수 있습니다".encode()
                    in response.data,
                    status == "paid",
                )

    def test_order_create_rejects_cart_quantity_over_current_stock_without_writes(self):
        self.supabase.tables["carts"] = [self._checkout_cart_row(stock=3, quantity=4)]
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
                "/order/create",
                data={
                    "recipient_name": "홍길동",
                    "phone_number": "010-1234-5678",
                    "address": "서울시 강남구",
                },
            )

        self.assertEqual(response.status_code, 409)
        self.assertIn("현재 재고(3개)를 초과합니다.".encode(), response.data)
        self.assertNotIn("orders", self.supabase.insert_payloads)
        self.assertNotIn("order_items", self.supabase.insert_payloads)

    def test_dummy_payment_is_disabled_outside_debug_or_test_mode(self):
        self.supabase.tables["carts"] = [self._checkout_cart_row()]
        self.app.config.update(TESTING=False, DEBUG=False)
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ):
            checkout_page = self.client.get("/order/checkout")
            payment_response = self.client.post(
                "/order/create",
                data={
                    "recipient_name": "홍길동",
                    "phone_number": "010-1234-5678",
                    "address": "서울시 강남구",
                    "memo": "",
                },
            )

        self.assertRegex(
            checkout_page.get_data(as_text=True),
            re.compile(r'<button[^>]*id="checkout-submit"[^>]*disabled'),
        )
        self.assertEqual(payment_response.status_code, 403)
        self.assertIn("API 개별 테스트 연동 키".encode(), payment_response.data)

    def test_dummy_payment_flag_does_not_allow_order_without_keys(self):
        self.supabase.tables["carts"] = [self._checkout_cart_row()]
        self.app.config.update(TESTING=False, DEBUG=False)
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch.dict(os.environ, {"DUMMY_PAYMENT_ENABLED": "true"}), patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client",
            return_value=self.supabase,
        ):
            checkout_page = self.client.get("/order/checkout")
            payment_response = self.client.post(
                "/order/create",
                data={
                    "recipient_name": "홍길동",
                    "phone_number": "010-1234-5678",
                    "address": "서울시 강남구",
                },
            )

        self.assertRegex(
            checkout_page.get_data(as_text=True),
            re.compile(r'<button[^>]*id="checkout-submit"[^>]*disabled'),
        )
        self.assertEqual(payment_response.status_code, 403)
        self.assertNotIn("orders", self.supabase.insert_payloads)

    def test_toss_order_waits_for_payment_before_stock_or_cart_changes(self):
        self.supabase.tables["carts"] = [
            self._checkout_cart_row(quantity=2, sale_price=14900)
        ]
        self.products[0]["sale_price"] = 14900
        with self.client.session_transaction(base_url="http://127.0.0.1:5000") as browser_session:
            browser_session["user_id"] = "user-123"

        with patch.dict(
            os.environ,
            {
                "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
                "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
            },
        ), patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main._get_toss_payment_by_order_id",
            return_value=None,
        ):
            checkout_page = self.client.get(
                "/order/checkout", base_url="http://127.0.0.1:5000"
            )
            response = self.client.post(
                "/order/create",
                base_url="http://127.0.0.1:5000",
                data={
                    "recipient_name": "홍길동",
                    "phone_number": "010-1234-5678",
                    "postcode": "06236",
                    "address": "서울시 강남구",
                    "address_detail": "101호",
                },
            )
            payment_page = self.client.get(
                response.headers["Location"], base_url="http://127.0.0.1:5000"
            )

        order = self.supabase.tables["orders"][0]
        self.assertIn("토스 결제 계속하기".encode(), checkout_page.data)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/payment/checkout/order-1", response.headers["Location"])
        self.assertEqual(payment_page.status_code, 200)
        self.assertIn("아직 결제가 완료되지 않았습니다".encode(), payment_page.data)
        self.assertIn("토스 결제창 열기".encode(), payment_page.data)
        self.assertIn(b"value: 32800", payment_page.data)
        self.assertIn("test_ck_example".encode(), payment_page.data)
        self.assertNotIn("test_sk_example".encode(), payment_page.data)
        self.assertIn(b"http://127.0.0.1:5000/payment/success", payment_page.data)
        self.assertEqual(order["status"], "pending")
        self.assertEqual(order["total_amount"], 32800)
        self.assertEqual(order["shipping_fee"], 3000)
        self.assertNotIn("cart_id", self.supabase.insert_payloads["order_items"][0])
        self.assertEqual(self.options[1]["stock"], 3)
        self.assertEqual(len(self.supabase.tables["carts"]), 1)

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_pending_order_checkout_checks_toss_before_retry(self):
        self.supabase.tables["orders"] = [{
            "id": "order-1", "profile_id": "user-123",
            "order_number": "VF-ORDER-1", "status": "pending",
            "total_amount": 22900, "shipping_fee": 3000, "payment_key": None,
            "recipient_name": "홍길동", "recipient_phone": "01012345678",
        }]
        self.supabase.tables["order_items"] = [{
            "order_id": "order-1", "product_id": self.product_id,
            "option_id": "option-red-m", "product_name": "상품",
            "quantity": 1, "price": 19900,
        }]
        self.products[0]["sale_price"] = 19900
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        with patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main._get_toss_payment_by_order_id",
            side_effect=[None, {"status": "DONE"}, requests.Timeout(), ValueError()],
        ) as lookup:
            available = self.client.get("/payment/checkout/order-1")
            completed = self.client.get("/payment/checkout/order-1")
            timeout = self.client.get("/payment/checkout/order-1")
            invalid = self.client.get("/payment/checkout/order-1")
        self.assertEqual(available.status_code, 200)
        self.assertIn("토스 결제창 열기".encode(), available.data)
        self.assertEqual(completed.status_code, 409)
        self.assertIn("기존 결제 내역이 있습니다".encode(), completed.data)
        for response in (timeout, invalid):
            self.assertEqual(response.status_code, 502)
            self.assertNotIn(b"js.tosspayments.com", response.data)
        lookup.assert_called_with("VF-ORDER-1", "test_sk_example")

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_pending_order_retry_rechecks_current_stock_and_price(self):
        self.supabase.tables["orders"] = [{
            "id": "order-1", "profile_id": "user-123",
            "order_number": "VF-ORDER-1", "status": "pending",
            "total_amount": 22900, "shipping_fee": 3000, "payment_key": None,
            "recipient_name": "홍길동", "recipient_phone": "01012345678",
        }]
        self.supabase.tables["order_items"] = [{
            "order_id": "order-1", "product_id": self.product_id,
            "option_id": "option-red-m", "product_name": "상품",
            "quantity": 1, "price": 19900,
        }]
        self.products[0]["sale_price"] = 19900
        self.options[1]["stock"] = 0
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        with patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main._get_toss_payment_by_order_id", return_value=None,
        ):
            out_of_stock = self.client.get("/payment/checkout/order-1")
            self.options[1]["stock"] = 3
            self.products[0]["sale_price"] = 21900
            changed_price = self.client.get("/payment/checkout/order-1")
        self.assertEqual(out_of_stock.status_code, 409)
        self.assertIn("재고가 부족합니다".encode(), out_of_stock.data)
        self.assertEqual(changed_price.status_code, 409)
        self.assertIn("상품 가격이 변경되었습니다".encode(), changed_price.data)
        self.assertNotIn(b"js.tosspayments.com", changed_price.data)

    def test_toss_order_lookup_only_accepts_payment_not_found(self):
        from app.routes.main import _get_toss_payment_by_order_id

        response = Mock(status_code=404)
        response.json.return_value = {"code": "NOT_FOUND_PAYMENT"}
        with patch("app.routes.main.requests.get", return_value=response) as get:
            self.assertIsNone(_get_toss_payment_by_order_id("VF-ORDER-1", "test_sk_example"))
        get.assert_called_once_with(
            "https://api.tosspayments.com/v1/payments/orders/VF-ORDER-1",
            auth=("test_sk_example", ""), timeout=10,
        )
        response.json.return_value = {"code": "NOT_FOUND"}
        response.raise_for_status.side_effect = requests.HTTPError()
        with patch("app.routes.main.requests.get", return_value=response):
            with self.assertRaises(requests.HTTPError):
                _get_toss_payment_by_order_id("VF-ORDER-1", "test_sk_example")

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_payment_checkout_requires_owned_pending_order_and_rejects_zero_total(self):
        order = {
            "id": "order-1",
            "profile_id": "user-123",
            "order_number": "VF-ORDER-1",
            "status": "pending",
            "total_amount": 0,
            "shipping_fee": 0,
            "payment_key": None,
        }
        self.supabase.tables["orders"] = [order]
        self.supabase.tables["order_items"] = [
            {"order_id": "order-1", "product_name": "무료 상품", "quantity": 1, "price": 0}
        ]
        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ):
            anonymous = self.client.get("/payment/checkout/order-1")
            with self.client.session_transaction() as browser_session:
                browser_session["user_id"] = "another-user"
            foreign = self.client.get("/payment/checkout/order-1")
            with self.client.session_transaction() as browser_session:
                browser_session["user_id"] = "user-123"
            order["status"] = "paid"
            paid = self.client.get("/payment/checkout/order-1")
            order["status"] = "pending"
            free = self.client.get("/payment/checkout/order-1")
            with patch("app.routes.main._approve_toss_payment") as approve:
                free_callback = self.client.get(
                    "/order/payment/success",
                    query_string={
                        "orderId": "VF-ORDER-1",
                        "paymentKey": "payment-key",
                        "amount": "0",
                    },
                )

        self.assertEqual(anonymous.status_code, 302)
        self.assertEqual(foreign.status_code, 404)
        self.assertEqual(paid.status_code, 404)
        self.assertEqual(free.status_code, 409)
        self.assertIn("무료 주문은 지원하지 않습니다".encode(), free.data)
        self.assertNotIn(b"js.tosspayments.com", free.data)
        self.assertEqual(free_callback.status_code, 409)
        approve.assert_not_called()

    def test_preferred_toss_key_pair_is_not_mixed_with_legacy_keys(self):
        from app.routes.main import _toss_payment_enabled

        with patch.dict(os.environ, {
            "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
            "TOSSPAYMENTS_SECRET_KEY": "",
            "TOSS_CLIENT_KEY": "test_ck_legacy",
            "TOSS_SECRET_KEY": "test_sk_legacy",
        }):
            self.assertFalse(_toss_payment_enabled())

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_order_create_rejects_price_changed_after_cart_read(self):
        self.supabase.tables["carts"] = [self._checkout_cart_row()]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client",
            return_value=self.supabase,
        ):
            response = self.client.post(
                "/order/create",
                data={
                    "recipient_name": "홍길동",
                    "phone_number": "010-1234-5678",
                    "address": "서울시 강남구",
                },
            )
        self.assertEqual(response.status_code, 409)
        self.assertIn("상품 가격이 변경되었습니다".encode(), response.data)
        self.assertEqual(self.supabase.tables["orders"][0]["status"], "pending")
        self.assertEqual(self.supabase.tables["orders"][0]["total_amount"], 0)
        self.assertEqual(self.options[1]["stock"], 3)
        self.assertEqual(len(self.supabase.tables["carts"]), 1)

    def test_toss_approval_uses_requests_and_http_basic_auth(self):
        from app.routes.main import _approve_toss_payment

        payment = {"status": "DONE", "paymentKey": "payment-key"}
        response = SimpleNamespace(json=lambda: payment, raise_for_status=lambda: None)
        with patch("app.routes.main.requests.post", return_value=response) as post:
            result = _approve_toss_payment(
                "payment-key", "VF-ORDER-1", 22900, "test_sk_example"
            )

        self.assertEqual(result, payment)
        post.assert_called_once_with(
            "https://api.tosspayments.com/v1/payments/confirm",
            auth=("test_sk_example", ""),
            headers={"Idempotency-Key": "confirm-VF-ORDER-1"},
            json={"paymentKey": "payment-key", "orderId": "VF-ORDER-1", "amount": 22900},
            timeout=10,
        )

    def test_toss_approval_recovers_already_processed_payment(self):
        from app.routes.main import _approve_toss_payment

        rejected = SimpleNamespace(json=lambda: {"code": "ALREADY_PROCESSED_PAYMENT"})
        payment = {"status": "DONE", "paymentKey": "payment-key"}
        recovered = SimpleNamespace(json=lambda: payment, raise_for_status=lambda: None)
        with patch("app.routes.main.requests.post", return_value=rejected) as post, patch(
            "app.routes.main.requests.get", return_value=recovered,
        ) as get:
            result = _approve_toss_payment(
                "payment-key", "VF-ORDER-1", 22900, "test_sk_example"
            )
        self.assertEqual(result, payment)
        self.assertEqual(post.call_args.kwargs["headers"]["Idempotency-Key"], "confirm-VF-ORDER-1")
        get.assert_called_once_with(
            "https://api.tosspayments.com/v1/payments/payment-key",
            auth=("test_sk_example", ""),
            timeout=10,
        )

    def test_live_toss_keys_do_not_enable_payment(self):
        self.supabase.tables["carts"] = [self._checkout_cart_row()]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch.dict(
            os.environ,
            {
                "TOSSPAYMENTS_CLIENT_KEY": "live_ck_example",
                "TOSSPAYMENTS_SECRET_KEY": "live_sk_example",
            },
        ), patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch("app.routes.main._approve_toss_payment") as approve_payment:
            response = self.client.post(
                "/order/create",
                data={
                    "recipient_name": "홍길동",
                    "phone_number": "010-1234-5678",
                    "address": "서울시 강남구",
                },
            )
            callback = self.client.get(
                "/order/payment/success",
                query_string={"orderId": "order", "paymentKey": "key", "amount": "1000"},
            )
            failed = self.client.get("/order/payment/fail?order_id=order")

        self.assertEqual(response.status_code, 403)
        self.assertEqual(callback.status_code, 503)
        self.assertEqual(failed.status_code, 200)
        self.assertNotIn("orders", self.supabase.insert_payloads)
        approve_payment.assert_not_called()

    def test_payment_page_rejects_unconfigured_external_origin(self):
        from app.routes.main import _render_payment_page

        order = {"total_amount": 1000, "shipping_fee": 0}
        items = [{"product_name": "테스트 상품"}]

        with self.app.test_request_context(base_url="https://untrusted.example"):
            page, status = _render_payment_page(order, items)

        self.assertEqual(status, 503)
        self.assertIn("결제 리디렉션 주소가 설정되지 않았습니다.", page)

    def test_incomplete_toss_keys_do_not_enable_dummy_payment(self):
        self.supabase.tables["carts"] = [self._checkout_cart_row()]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch.dict(
            os.environ,
            {"TOSSPAYMENTS_CLIENT_KEY": "test_ck_example"},
        ), patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ):
            response = self.client.post(
                "/order/create",
                data={
                    "recipient_name": "홍길동",
                    "phone_number": "010-1234-5678",
                    "address": "서울시 강남구",
                },
            )

        self.assertEqual(response.status_code, 403)
        self.assertNotIn("orders", self.supabase.insert_payloads)

    def test_toss_success_rejects_amount_mismatch_before_approval(self):
        self.supabase.tables["orders"] = [
            {
                "id": "order-1",
                "order_number": "VF-ORDER-1",
                "profile_id": "user-123",
                "status": "pending",
                "total_amount": 22900,
                "shipping_fee": 3000,
                "payment_key": None,
            }
        ]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch.dict(
            os.environ,
            {"TOSS_CLIENT_KEY": "test_ck_example", "TOSS_SECRET_KEY": "test_sk_example"},
        ), patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client",
            return_value=self.supabase,
        ), patch("app.routes.main._approve_toss_payment") as approve_payment:
            response = self.client.get(
                "/order/payment/success",
                query_string={
                    "orderId": "VF-ORDER-1",
                    "paymentKey": "payment-key",
                    "amount": "22901",
                },
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("결제 금액이 주문 금액과 일치하지 않습니다.".encode(), response.data)
        approve_payment.assert_not_called()

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_toss_success_rejects_invalid_won_and_foreign_orders(self):
        order = {
            "id": "order-1",
            "order_number": "VF-ORDER-1",
            "profile_id": "user-123",
            "status": "pending",
            "total_amount": "22900.00",
            "shipping_fee": 3000,
            "payment_key": None,
        }
        self.supabase.tables["orders"] = [order]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch("app.routes.main._approve_toss_payment") as approve:
            for value in ("22900.0", "22900.1", "-1", "1e3", "NaN", "+22900", "9007199254740992"):
                response = self.client.get(
                    "/payment/success",
                    query_string={"orderId": "VF-ORDER-1", "paymentKey": "key", "amount": value},
                )
                self.assertEqual(response.status_code, 400, value)
            order["total_amount"] = "22900.1"
            fractional = self.client.get(
                "/payment/success",
                query_string={"orderId": "VF-ORDER-1", "paymentKey": "key", "amount": "22900"},
            )
            order["profile_id"] = "other-user"
            foreign = self.client.get(
                "/payment/success",
                query_string={"orderId": "VF-ORDER-1", "paymentKey": "key", "amount": "22900"},
            )
        self.assertEqual(fractional.status_code, 409)
        self.assertEqual(foreign.status_code, 404)
        approve.assert_not_called()

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_old_subtotal_only_pending_order_cannot_reach_payment(self):
        self.supabase.tables["orders"] = [{
            "id": "order-1", "order_number": "VF-ORDER-1",
            "profile_id": "user-123", "status": "pending",
            "total_amount": 19900, "shipping_fee": 3000, "payment_key": None,
        }]
        self.supabase.tables["order_items"] = [{
            "order_id": "order-1", "product_name": "상품", "price": 19900, "quantity": 1,
        }]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        with patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch("app.routes.main._approve_toss_payment") as approve:
            checkout = self.client.get("/payment/checkout/order-1")
            callback = self.client.get(
                "/payment/success",
                query_string={"orderId": "VF-ORDER-1", "paymentKey": "key", "amount": "19900"},
            )
        self.assertEqual(checkout.status_code, 409)
        self.assertIn("이전 방식으로 저장된 주문입니다.".encode(), checkout.data)
        self.assertEqual(callback.status_code, 409)
        approve.assert_not_called()

    def test_toss_success_approves_and_completes_matching_order(self):
        self.supabase.tables["orders"] = [
            {
                "id": "order-1",
                "order_number": "VF-ORDER-1",
                "profile_id": "user-123",
                "status": "pending",
                "total_amount": "22900.00",
                "shipping_fee": 3000,
                "payment_key": None,
            }
        ]
        self.supabase.tables["order_items"] = [
            {
                "id": "item-1",
                "order_id": "order-1",
                "product_id": self.product_id,
                "option_id": "option-red-m",
                "quantity": 1,
                "price": 19900,
            }
        ]
        self.supabase.tables["carts"] = [self._checkout_cart_row()]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        def apply_rpc(name, params):
            self.assertEqual(name, "complete_payment")
            self.assertEqual(params, {
                "p_order_id": "order-1",
                "p_profile_id": "user-123",
                "p_payment_key": "payment-key",
                "p_amount": 22900,
            })
            self.supabase.tables["orders"][0].update(
                {"status": "paid", "payment_key": "payment-key"}
            )
            return SimpleNamespace(execute=lambda: SimpleNamespace(data="applied"))

        with patch.dict(
            os.environ,
            {"TOSS_CLIENT_KEY": "test_ck_example", "TOSS_SECRET_KEY": "test_sk_example"},
        ), patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client",
            return_value=self.supabase,
        ), patch.object(
            self.supabase, "rpc", create=True, side_effect=apply_rpc
        ) as rpc, patch(
            "app.routes.main._approve_toss_payment",
            return_value={
                "status": "DONE",
                "paymentKey": "payment-key",
                "orderId": "VF-ORDER-1",
                "totalAmount": 22900,
            },
        ) as approve_payment:
            response = self.client.get(
                "/order/payment/success",
                query_string={
                    "orderId": "VF-ORDER-1",
                    "paymentKey": "payment-key",
                    "amount": "22900",
                },
            )
            replay = self.client.get(
                "/order/payment/success",
                query_string={
                    "orderId": "VF-ORDER-1",
                    "paymentKey": "payment-key",
                    "amount": "22900",
                },
            )

        self.assertEqual(response.status_code, 302)
        self.assertIn("/order/complete/order-1", response.headers["Location"])
        self.assertEqual(replay.status_code, 302)
        approve_payment.assert_called_once_with(
            "payment-key",
            "VF-ORDER-1",
            22900,
            "test_sk_example",
        )
        self.assertEqual(self.supabase.tables["orders"][0]["status"], "paid")
        self.assertEqual(self.supabase.tables["orders"][0]["payment_key"], "payment-key")
        rpc.assert_called_once()

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_toss_rpc_already_applied_is_success(self):
        self.supabase.tables["orders"] = [{
            "id": "order-1", "order_number": "VF-ORDER-1",
            "profile_id": "user-123", "status": "pending",
            "total_amount": 22900, "shipping_fee": 3000, "payment_key": None,
        }]
        self.supabase.tables["order_items"] = [
            {"order_id": "order-1", "quantity": 1, "price": 19900}
        ]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        with patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client", return_value=self.supabase,
        ), patch.object(
            self.supabase, "rpc", create=True,
            return_value=SimpleNamespace(execute=lambda: SimpleNamespace(data="already_applied")),
        ), patch(
            "app.routes.main._approve_toss_payment",
            return_value={
                "status": "DONE", "paymentKey": "payment-key",
                "orderId": "VF-ORDER-1", "totalAmount": 22900,
            },
        ):
            response = self.client.get(
                "/payment/success",
                query_string={"orderId": "VF-ORDER-1", "paymentKey": "payment-key", "amount": "22900"},
            )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/order/complete/order-1", response.headers["Location"])

    def test_toss_rpc_failure_does_not_report_success(self):
        self.supabase.tables["orders"] = [
            {
                "id": "order-1",
                "order_number": "VF-ORDER-1",
                "profile_id": "user-123",
                "status": "pending",
                "total_amount": 22900,
                "shipping_fee": 3000,
                "payment_key": None,
            }
        ]
        self.supabase.tables["order_items"] = [
            {
                "id": "item-1",
                "order_id": "order-1",
                "product_id": self.product_id,
                "option_id": "option-red-m",
                "quantity": 1,
                "price": 19900,
            }
        ]
        self.supabase.tables["carts"] = [self._checkout_cart_row()]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        rpc_execution = Mock(side_effect=[
            RuntimeError("RPC 요청 실패"),
            SimpleNamespace(data="unexpected"),
        ])
        with patch.dict(
            os.environ,
            {"TOSS_CLIENT_KEY": "test_ck_example", "TOSS_SECRET_KEY": "test_sk_example"},
        ), patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client",
            return_value=self.supabase,
        ), patch.object(
            self.supabase, "rpc", create=True,
            return_value=SimpleNamespace(execute=rpc_execution),
        ), patch(
            "app.routes.main._approve_toss_payment",
            return_value={
                "status": "DONE",
                "paymentKey": "payment-key",
                "orderId": "VF-ORDER-1",
                "totalAmount": 22900,
            },
        ) as approve_payment:
            params = {"orderId": "VF-ORDER-1", "paymentKey": "payment-key", "amount": "22900"}
            response = self.client.get("/order/payment/success", query_string=params)
            unexpected = self.client.get("/order/payment/success", query_string=params)

        self.assertEqual(response.status_code, 502)
        self.assertEqual(unexpected.status_code, 502)
        self.assertEqual(self.supabase.tables["orders"][0]["status"], "pending")
        self.assertIsNone(self.supabase.tables["orders"][0]["payment_key"])
        self.assertEqual(self.options[1]["stock"], 3)
        self.assertEqual(len(self.supabase.tables["carts"]), 1)
        self.assertEqual(approve_payment.call_count, 2)

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_missing_rpc_configuration_blocks_approval(self):
        self.supabase.tables["orders"] = [{
            "id": "order-1", "order_number": "VF-ORDER-1",
            "profile_id": "user-123", "status": "pending",
            "total_amount": 22900, "shipping_fee": 3000, "payment_key": None,
        }]
        self.supabase.tables["order_items"] = [
            {"order_id": "order-1", "quantity": 1, "price": 19900}
        ]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        with patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client", side_effect=RuntimeError("설정 오류"),
        ), patch("app.routes.main._approve_toss_payment") as approve:
            response = self.client.get(
                "/payment/success",
                query_string={"orderId": "VF-ORDER-1", "paymentKey": "key", "amount": "22900"},
            )
        self.assertEqual(response.status_code, 503)
        approve.assert_not_called()

    def test_toss_approval_timeout_requires_recovery(self):
        self.supabase.tables["orders"] = [
            {
                "id": "order-1",
                "order_number": "VF-ORDER-1",
                "profile_id": "user-123",
                "status": "pending",
                "total_amount": 22900,
                "shipping_fee": 3000,
                "payment_key": None,
            }
        ]
        self.supabase.tables["order_items"] = [
            {"order_id": "order-1", "quantity": 1, "price": 19900}
        ]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch.dict(
            os.environ,
            {"TOSS_CLIENT_KEY": "test_ck_example", "TOSS_SECRET_KEY": "test_sk_example"},
        ), patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main._approve_toss_payment",
            side_effect=requests.ConnectionError("연결 실패"),
        ) as approve_payment:
            params = {"orderId": "VF-ORDER-1", "paymentKey": "payment-key", "amount": "22900"}
            response = self.client.get("/order/payment/success", query_string=params)

        self.assertEqual(response.status_code, 502)
        self.assertEqual(self.supabase.tables["orders"][0]["status"], "pending")
        self.assertIsNone(self.supabase.tables["orders"][0]["payment_key"])
        self.assertEqual(self.options[1]["stock"], 3)
        approve_payment.assert_called_once()

    def test_payment_fail_displays_message_escaped_and_has_default(self):
        response = self.client.get(
            "/payment/fail", query_string={"message": "<script>alert(1)</script>"}
        )
        cancelled = self.client.get(
            "/payment/fail", query_string={"code": "PAY_PROCESS_CANCELED"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertIn(b"&lt;script&gt;alert(1)&lt;/script&gt;", response.data)
        self.assertNotIn(b"<script>alert(1)</script>", response.data)
        self.assertIn("결제가 취소되었습니다".encode(), cancelled.data)

    def _paid_order_for_cancel(self):
        order = {
            "id": "order-1",
            "profile_id": "user-123",
            "order_number": "VF-ORDER-1",
            "status": "paid",
            "total_amount": 22900,
            "shipping_fee": 3000,
            "payment_key": "payment-key",
            "shipping_address": "서울시 강남구",
        }
        self.supabase.tables["orders"] = [order]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
            browser_session["payment_cancel_csrf"] = "test-csrf-token"
        return order

    def _toss_payment_for_cancel(self, status="DONE"):
        return {
            "paymentKey": "payment-key",
            "orderId": "VF-ORDER-1",
            "currency": "KRW",
            "totalAmount": 22900,
            "balanceAmount": 0 if status == "CANCELED" else 22900,
            "status": status,
            "cancels": (
                [{"cancelStatus": "DONE", "cancelAmount": 22900}]
                if status == "CANCELED" else None
            ),
        }

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_paid_order_page_shows_csrf_protected_cancel_form(self):
        order = self._paid_order_for_cancel()
        self.supabase.tables["order_items"] = [{
            "order_id": "order-1", "product_name": "상품", "color": "블랙",
            "size": "M", "price": 19900, "quantity": 1,
        }]
        with patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ):
            paid = self.client.get("/order/complete/order-1")
            order["status"] = "cancelled"
            cancelled = self.client.get("/order/complete/order-1")
        self.assertIn(b'action="/payment/cancel/order-1"', paid.data)
        self.assertIn(b'name="csrf_token" value="test-csrf-token"', paid.data)
        self.assertNotIn(b"payment-key", paid.data)
        self.assertNotIn(b'action="/payment/cancel/order-1"', cancelled.data)
        self.assertIn("주문이 취소되었습니다".encode(), cancelled.data)

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_cancel_requires_login_csrf_owner_and_paid_order(self):
        anonymous = self.client.post("/payment/cancel/order-1")
        order = self._paid_order_for_cancel()
        with patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch("app.routes.main._get_toss_payment") as get_payment, patch(
            "app.routes.main._trusted_supabase_client"
        ) as trusted:
            missing_token = self.client.post("/payment/cancel/order-1")
            partial = self.client.post(
                "/payment/cancel/order-1",
                data={"csrf_token": "test-csrf-token", "cancelAmount": "1000"},
            )
            order["profile_id"] = "other-user"
            foreign = self.client.post(
                "/payment/cancel/order-1", data={"csrf_token": "test-csrf-token"}
            )
            order["profile_id"] = "user-123"
            order["status"] = "pending"
            pending = self.client.post(
                "/payment/cancel/order-1", data={"csrf_token": "test-csrf-token"}
            )
        self.assertEqual(anonymous.status_code, 302)
        self.assertEqual(missing_token.status_code, 403)
        self.assertEqual(partial.status_code, 403)
        self.assertEqual(foreign.status_code, 404)
        self.assertEqual(pending.status_code, 409)
        get_payment.assert_not_called()
        trusted.assert_not_called()

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_cancel_calls_rpc_only_after_confirmed_full_cancellation(self):
        self._paid_order_for_cancel()
        with patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client", return_value=self.supabase,
        ), patch.object(
            self.supabase, "rpc", create=True,
            return_value=SimpleNamespace(execute=lambda: SimpleNamespace(data="applied")),
        ) as rpc, patch(
            "app.routes.main._get_toss_payment",
            return_value=self._toss_payment_for_cancel(),
        ), patch(
            "app.routes.main._cancel_toss_payment",
            return_value=self._toss_payment_for_cancel("CANCELED"),
        ) as cancel:
            response = self.client.post(
                "/payment/cancel/order-1", data={"csrf_token": "test-csrf-token"}
            )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.headers["Location"], "/order/complete/order-1")
        cancel.assert_called_once_with("payment-key", "VF-ORDER-1", "test_sk_example")
        rpc.assert_called_once_with("cancel_payment", {
            "p_order_id": "order-1",
            "p_profile_id": "user-123",
            "p_payment_key": "payment-key",
        })

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_cancel_reconciles_verified_cancellation_without_repeating_toss_request(self):
        self._paid_order_for_cancel()
        with patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client", return_value=self.supabase,
        ), patch.object(
            self.supabase, "rpc", create=True,
            return_value=SimpleNamespace(execute=lambda: SimpleNamespace(data="already_applied")),
        ) as rpc, patch(
            "app.routes.main._get_toss_payment",
            return_value=self._toss_payment_for_cancel("CANCELED"),
        ), patch("app.routes.main._cancel_toss_payment") as cancel:
            response = self.client.post(
                "/payment/cancel/order-1", data={"csrf_token": "test-csrf-token"}
            )
        self.assertEqual(response.status_code, 302)
        cancel.assert_not_called()
        rpc.assert_called_once()

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_cancel_rejects_partial_or_mismatched_toss_payments(self):
        self._paid_order_for_cancel()
        with patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client", return_value=self.supabase,
        ), patch.object(self.supabase, "rpc", create=True) as rpc, patch(
            "app.routes.main._get_toss_payment"
        ) as get_payment, patch("app.routes.main._cancel_toss_payment") as cancel:
            for change in (
                {"balanceAmount": 10000},
                {"paymentKey": "wrong-key"},
                {"status": "PARTIAL_CANCELED"},
                {"currency": "USD"},
            ):
                get_payment.return_value = {**self._toss_payment_for_cancel(), **change}
                response = self.client.post(
                    "/payment/cancel/order-1", data={"csrf_token": "test-csrf-token"}
                )
                self.assertEqual(response.status_code, 409)
            get_payment.side_effect = requests.Timeout("timeout")
            unavailable = self.client.post(
                "/payment/cancel/order-1", data={"csrf_token": "test-csrf-token"}
            )
            self.assertEqual(unavailable.status_code, 502)
        rpc.assert_not_called()
        cancel.assert_not_called()

    @patch.dict(os.environ, {
        "TOSSPAYMENTS_CLIENT_KEY": "test_ck_example",
        "TOSSPAYMENTS_SECRET_KEY": "test_sk_example",
    })
    def test_cancel_rpc_error_or_ambiguous_toss_result_never_reports_success(self):
        self._paid_order_for_cancel()
        rpc_result = SimpleNamespace(execute=Mock(side_effect=[
            RuntimeError("RPC 오류"), SimpleNamespace(data="unexpected"),
        ]))
        incomplete = self._toss_payment_for_cancel("CANCELED")
        incomplete["cancels"] = [
            {"cancelStatus": "DONE", "cancelAmount": 10000},
            {"cancelStatus": "DONE", "cancelAmount": 12900},
        ]
        with patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main._trusted_supabase_client", return_value=self.supabase,
        ), patch.object(
            self.supabase, "rpc", create=True, return_value=rpc_result
        ) as rpc, patch(
            "app.routes.main._get_toss_payment", return_value=self._toss_payment_for_cancel(),
        ), patch(
            "app.routes.main._cancel_toss_payment",
            side_effect=[
                incomplete, requests.Timeout("timeout"),
                self._toss_payment_for_cancel("CANCELED"),
                self._toss_payment_for_cancel("CANCELED"),
            ],
        ):
            responses = [
                self.client.post(
                    "/payment/cancel/order-1", data={"csrf_token": "test-csrf-token"}
                )
                for _ in range(4)
            ]
        self.assertEqual([response.status_code for response in responses], [409, 502, 502, 502])
        self.assertIn("복구".encode(), responses[2].data)
        self.assertEqual(rpc.call_count, 2)

    def test_toss_cancel_request_uses_full_amount_and_idempotency_key(self):
        from app.routes.main import _cancel_toss_payment

        payload = self._toss_payment_for_cancel("CANCELED")
        response = SimpleNamespace(json=lambda: payload, raise_for_status=lambda: None)
        with patch("app.routes.main.requests.post", return_value=response) as post:
            result = _cancel_toss_payment("payment/key", "VF-ORDER-1", "test_sk_example")
        self.assertEqual(result, payload)
        post.assert_called_once_with(
            "https://api.tosspayments.com/v1/payments/payment%2Fkey/cancel",
            auth=("test_sk_example", ""),
            headers={"Idempotency-Key": "cancel-VF-ORDER-1"},
            json={"cancelReason": "주문 취소 요청"},
            timeout=10,
        )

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

    def test_add_to_cart_accumulates_existing_item_without_duplicate(self):
        self.supabase.tables["carts"] = [{
            "id": "cart-1",
            "profile_id": "user-123",
            "product_id": self.product_id,
            "option_id": "option-red-m",
            "quantity": 1,
        }]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        with patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ):
            response = self.client.post(
                f"/products/{self.product_id}/cart",
                data={"option_id": "option-red-m", "quantity": "2"},
            )
        self.assertEqual(response.status_code, 302)
        self.assertIn("notice=cart_added", response.headers["Location"])
        self.assertEqual(len(self.supabase.tables["carts"]), 1)
        self.assertEqual(self.supabase.tables["carts"][0]["quantity"], 3)

    def test_add_to_cart_rejects_accumulated_quantity_above_stock(self):
        self.supabase.tables["carts"] = [{
            "id": "cart-1",
            "profile_id": "user-123",
            "product_id": self.product_id,
            "option_id": "option-red-m",
            "quantity": 2,
        }]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        with patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ):
            response = self.client.post(
                f"/products/{self.product_id}/cart",
                data={"option_id": "option-red-m", "quantity": "2"},
            )
        self.assertEqual(response.status_code, 302)
        self.assertIn("notice=stock_insufficient", response.headers["Location"])
        self.assertEqual(self.supabase.tables["carts"][0]["quantity"], 2)

    def test_cart_add_json_uses_option_product_and_accumulates_quantity(self):
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        self.supabase.tables["carts"] = [
            {
                "id": "cart-1",
                "profile_id": "user-123",
                "product_id": "old-product-id",
                "option_id": "option-red-m",
                "quantity": 1,
            }
        ]

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ) as authenticated_client:
            response = self.client.post(
                "/cart/add",
                json={"option_id": "option-red-m", "quantity": 2},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {"success": True, "message": "장바구니에 담겼습니다"},
        )
        self.assertEqual(self.supabase.tables["carts"][0]["product_id"], self.product_id)
        self.assertEqual(self.supabase.tables["carts"][0]["quantity"], 3)
        authenticated_client.assert_called_once()

    def test_add_to_cart_retries_concurrent_insert(self):
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        original_execute = FakeSupabaseQuery.execute
        raced = False

        def execute_with_race(query):
            nonlocal raced
            if query.table_name == "carts" and query.inserted_data and not raced:
                raced = True
                self.supabase.tables["carts"] = [{
                    "id": "cart-1", "profile_id": "user-123",
                    "product_id": self.product_id, "option_id": "option-red-m",
                    "quantity": 1,
                }]
            return original_execute(query)

        with patch.object(FakeSupabaseQuery, "execute", execute_with_race), patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ):
            response = self.client.post(
                f"/products/{self.product_id}/cart",
                data={"option_id": "option-red-m", "quantity": "2"},
            )
        self.assertTrue(raced)
        self.assertIn("notice=cart_added", response.headers["Location"])
        self.assertEqual(self.supabase.tables["carts"][0]["quantity"], 3)

    def test_cart_add_rechecks_stock_after_concurrent_update(self):
        self.supabase.tables["carts"] = [{
            "id": "cart-1", "profile_id": "user-123",
            "product_id": self.product_id, "option_id": "option-red-m", "quantity": 1,
        }]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        original_execute = FakeSupabaseQuery.execute
        raced = False

        def execute_with_race(query):
            nonlocal raced
            if query.table_name == "carts" and query.updated_data and not raced:
                raced = True
                self.supabase.tables["carts"][0]["quantity"] = 2
            return original_execute(query)

        with patch.object(FakeSupabaseQuery, "execute", execute_with_race), patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ):
            response = self.client.post(
                "/cart/add", json={"option_id": "option-red-m", "quantity": 2},
            )
        self.assertTrue(raced)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.supabase.tables["carts"][0]["quantity"], 2)

    def test_cart_add_reports_database_error_without_success(self):
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        original_execute = FakeSupabaseQuery.execute

        def execute_with_error(query):
            if query.table_name == "carts" and query.inserted_data:
                raise APIError({
                    "message": "permission denied", "code": "42501",
                    "details": None, "hint": None,
                })
            return original_execute(query)

        with patch.object(FakeSupabaseQuery, "execute", execute_with_error), patch(
            "app.routes.auth.get_authenticated_supabase_client", return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client", return_value=self.supabase,
        ):
            response = self.client.post(
                "/cart/add", json={"option_id": "option-red-m", "quantity": 1},
            )
        self.assertEqual(response.status_code, 503)
        self.assertFalse(response.get_json()["success"])

    def test_cart_add_rejects_accumulated_quantity_over_stock_without_writing(self):
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"
        self.supabase.tables["carts"] = [
            {
                "profile_id": "user-123",
                "product_id": self.product_id,
                "option_id": "option-red-m",
                "quantity": 2,
            }
        ]

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ):
            response = self.client.post(
                "/cart/add",
                json={"option_id": "option-red-m", "quantity": 2},
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.get_json(),
            {"success": False, "message": "재고가 부족합니다(현재 3개)"},
        )
        self.assertEqual(self.supabase.upserted_cart_items, [])
        self.assertEqual(self.supabase.tables["carts"][0]["quantity"], 2)

    def test_cart_add_rejects_requested_quantity_over_stock_without_writing(self):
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
                "/cart/add",
                json={"option_id": "option-red-m", "quantity": 4},
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.get_json(),
            {"success": False, "message": "재고가 부족합니다(현재 3개)"},
        )
        self.assertEqual(self.supabase.upserted_cart_items, [])

    def test_cart_add_redirects_unauthenticated_user_to_login(self):
        response = self.client.post(
            "/cart/add",
            json={"option_id": "option-red-m", "quantity": 1},
        )

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].startswith("/auth/login"))

    def test_cart_quantity_update_returns_sale_price_subtotal(self):
        cart_item = {
            "id": "cart-item-1",
            "profile_id": "user-123",
            "product_id": self.product_id,
            "option_id": "option-red-m",
            "quantity": 1,
        }
        self.supabase.tables["carts"] = [cart_item]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ):
            response = self.client.patch(
                "/cart/cart-item-1",
                json={"quantity": 2},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {
                "success": True,
                "cart_id": "cart-item-1",
                "replaced_cart_id": None,
                "option_id": "option-red-m",
                "color": "레드",
                "size": "M",
                "stock": 3,
                "quantity": 2,
                "subtotal": 0,
            },
        )
        self.assertEqual(cart_item["quantity"], 2)

    def test_cart_quantity_update_cannot_access_another_users_item(self):
        self.supabase.tables["carts"] = [
            {
                "id": "cart-item-1",
                "profile_id": "another-user",
                "product_id": self.product_id,
                "option_id": "option-red-m",
                "quantity": 1,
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
            response = self.client.patch(
                "/cart/cart-item-1",
                json={"quantity": 2},
            )

        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.supabase.tables["carts"][0]["quantity"], 1)

    def test_cart_quantity_update_rejects_below_one_without_update(self):
        cart_item = {
            "id": "cart-item-1",
            "profile_id": "user-123",
            "product_id": self.product_id,
            "option_id": "option-red-m",
            "quantity": 1,
        }
        self.supabase.tables["carts"] = [cart_item]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ):
            response = self.client.patch(
                "/cart/cart-item-1",
                json={"quantity": 0},
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(cart_item["quantity"], 1)

    def test_cart_quantity_update_rejects_quantity_above_stock_without_update(self):
        cart_item = {
            "id": "cart-item-1",
            "profile_id": "user-123",
            "product_id": self.product_id,
            "option_id": "option-red-m",
            "quantity": 1,
        }
        self.supabase.tables["carts"] = [cart_item]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ):
            response = self.client.patch(
                "/cart/cart-item-1",
                json={"quantity": 4},
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(
            response.get_json(),
            {"success": False, "message": "재고가 부족합니다(현재 3개)"},
        )
        self.assertEqual(cart_item["quantity"], 1)

    def test_cart_option_update_changes_variant_and_quantity(self):
        cart_item = {
            "id": "cart-item-1",
            "profile_id": "user-123",
            "product_id": self.product_id,
            "option_id": "option-red-m",
            "quantity": 3,
        }
        self.supabase.tables["carts"] = [cart_item]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ):
            response = self.client.patch(
                "/cart/cart-item-1",
                json={"option_id": "option-blue-m", "quantity": 1},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {
                "success": True,
                "cart_id": "cart-item-1",
                "replaced_cart_id": None,
                "option_id": "option-blue-m",
                "color": "블루",
                "size": "M",
                "stock": 1,
                "quantity": 1,
                "subtotal": 0,
            },
        )
        self.assertEqual(cart_item["option_id"], "option-blue-m")
        self.assertEqual(cart_item["quantity"], 1)

    def test_cart_option_update_replaces_existing_target_option(self):
        source_item = {
            "id": "source-item",
            "profile_id": "user-123",
            "product_id": self.product_id,
            "option_id": "option-red-m",
            "quantity": 3,
        }
        target_item = {
            "id": "target-item",
            "profile_id": "user-123",
            "product_id": self.product_id,
            "option_id": "option-blue-m",
            "quantity": 2,
        }
        self.supabase.tables["carts"] = [source_item, target_item]
        with self.client.session_transaction() as browser_session:
            browser_session["user_id"] = "user-123"

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=self.supabase,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=self.supabase,
        ):
            response = self.client.patch(
                "/cart/source-item",
                json={"option_id": "option-blue-m", "quantity": 1},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json(),
            {
                "success": True,
                "cart_id": "target-item",
                "replaced_cart_id": "source-item",
                "option_id": "option-blue-m",
                "color": "블루",
                "size": "M",
                "stock": 1,
                "quantity": 1,
                "subtotal": 0,
            },
        )
        self.assertEqual(self.supabase.tables["carts"], [target_item])
        self.assertEqual(target_item["quantity"], 1)

    def test_cart_delete_removes_only_the_signed_in_users_item(self):
        self.supabase.tables["carts"] = [
            {
                "id": "owned-item",
                "profile_id": "user-123",
                "product_id": self.product_id,
                "option_id": "option-red-m",
                "quantity": 1,
            },
            {
                "id": "other-item",
                "profile_id": "another-user",
                "product_id": self.product_id,
                "option_id": "option-red-m",
                "quantity": 1,
            },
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
            response = self.client.delete("/cart/owned-item")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), {"success": True})
        self.assertEqual(
            [item["id"] for item in self.supabase.tables["carts"]],
            ["other-item"],
        )

    def test_cart_delete_rejects_another_users_item_without_deleting_it(self):
        self.supabase.tables["carts"] = [
            {
                "id": "other-item",
                "profile_id": "another-user",
                "product_id": self.product_id,
                "option_id": "option-red-m",
                "quantity": 1,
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
            response = self.client.delete("/cart/other-item")

        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            [item["id"] for item in self.supabase.tables["carts"]],
            ["other-item"],
        )


if __name__ == "__main__":
    unittest.main()

import os
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from app import create_app


class AdminRoutesTestCase(unittest.TestCase):
    def setUp(self):
        self.session_dir = tempfile.TemporaryDirectory()
        self.environment = patch.dict(
            os.environ,
            {
                "FLASK_SECRET_KEY": "test-secret-key",
                "SESSION_FILE_DIR": self.session_dir.name,
                "SITE_URL": "https://shop.example",
                "SUPABASE_URL": "https://project.example",
                "SUPABASE_PUBLISHABLE_KEY": "test-publishable-key",
                "SUPABASE_SECRET_KEY": "test-service-role-key",
            },
        )
        self.environment.start()
        self.addCleanup(self.environment.stop)
        self.addCleanup(self.session_dir.cleanup)
        self.app = create_app()
        self.app.config["TESTING"] = True
        self.client = self.app.test_client()

    def set_session_user(self):
        with self.client.session_transaction() as auth_session:
            auth_session["user_id"] = "user-123"

    def profile_client(self, role):
        profile_query = unittest.mock.Mock()
        profile_query.select.return_value = profile_query
        profile_query.eq.return_value = profile_query
        profile_query.limit.return_value = profile_query
        profile_query.execute.return_value = SimpleNamespace(
            data=[{"role": role}]
        )
        client = SimpleNamespace(table=lambda table_name: profile_query)
        return client, profile_query

    def order_status_client(self, current_status, updated_orders=None):
        client, profile_role_query = self.profile_client("admin")
        orders_query = unittest.mock.Mock()
        orders_query.select.return_value = orders_query
        orders_query.eq.return_value = orders_query
        orders_query.limit.return_value = orders_query
        orders_query.update.return_value = orders_query
        orders_query.execute.side_effect = [
            SimpleNamespace(data=[{"status": current_status}]),
            SimpleNamespace(data=updated_orders or []),
        ]
        client.table = lambda table_name: (
            profile_role_query if table_name == "profiles" else orders_query
        )
        return client, orders_query

    def test_admin_redirects_when_user_id_is_missing(self):
        for path in (
            "/admin",
            "/admin/orders",
            "/admin/refunds",
            "/admin/orders/order-1",
            "/admin/products",
        ):
            with self.subTest(path=path):
                response = self.client.get(path)

                self.assertEqual(response.status_code, 302)
                self.assertEqual(
                    response.headers["Location"],
                    "/auth/login?error=login_required",
                )

    def test_admin_returns_forbidden_for_non_admin_profile(self):
        client, profile_query = self.profile_client("customer")
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ):
            response = self.client.get("/admin")

        self.assertEqual(response.status_code, 403)
        profile_query.select.assert_called_once_with("role")
        profile_query.eq.assert_called_once_with("id", "user-123")

    def test_admin_displays_dashboard_statistics_and_recent_orders(self):
        client, profile_role_query = self.profile_client("admin")
        orders_count_query = unittest.mock.Mock()
        orders_count_query.select.return_value = orders_count_query
        orders_count_query.gte.return_value = orders_count_query
        orders_count_query.lt.return_value = orders_count_query
        orders_count_query.neq.return_value = orders_count_query
        orders_count_query.execute.return_value = SimpleNamespace(count=4)

        revenue_query = unittest.mock.Mock()
        revenue_query.select.return_value = revenue_query
        revenue_query.gte.return_value = revenue_query
        revenue_query.lt.return_value = revenue_query
        revenue_query.in_.return_value = revenue_query
        revenue_query.execute.return_value = SimpleNamespace(
            data=[{"total_amount": 12000}, {"total_amount": 8000}]
        )

        refunds_query = unittest.mock.Mock()
        refunds_query.select.return_value = refunds_query
        refunds_query.eq.return_value = refunds_query
        refunds_query.execute.return_value = SimpleNamespace(count=2)

        profiles_count_query = unittest.mock.Mock()
        profiles_count_query.select.return_value = profiles_count_query
        profiles_count_query.execute.return_value = SimpleNamespace(count=17)

        recent_orders_query = unittest.mock.Mock()
        recent_orders_query.select.return_value = recent_orders_query
        recent_orders_query.order.return_value = recent_orders_query
        recent_orders_query.limit.return_value = recent_orders_query
        recent_orders_query.execute.return_value = SimpleNamespace(
            data=[
                {
                    "profile_id": "customer-1",
                    "order_number": "VF-ORDER-1",
                    "total_amount": 12000,
                    "status": "paid",
                    "created_at": "2026-12-30T10:30:00+00:00",
                }
            ]
        )

        recent_profiles_query = unittest.mock.Mock()
        recent_profiles_query.select.return_value = recent_profiles_query
        recent_profiles_query.in_.return_value = recent_profiles_query
        recent_profiles_query.execute.return_value = SimpleNamespace(
            data=[{"id": "customer-1", "email": "customer@example.com"}]
        )
        table_queries = {
            "orders": iter(
                [orders_count_query, revenue_query, recent_orders_query]
            ),
            "refunds": iter([refunds_query]),
            "profiles": iter(
                [profile_role_query, profiles_count_query, recent_profiles_query]
            ),
        }
        client.table = lambda table_name: next(table_queries[table_name])
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            response = self.client.get("/admin")

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("오늘 신규 주문 수", page)
        self.assertIn(">4<span class=\"fs-6 ms-1\">건</span>", page)
        self.assertIn("20,000원", page)
        self.assertIn(">2<span class=\"fs-6 ms-1\">건</span>", page)
        self.assertIn(">17<span class=\"fs-6 ms-1\">명</span>", page)
        self.assertIn("VF-ORDER-1", page)
        self.assertIn("customer@example.com", page)
        self.assertIn("12,000원", page)
        self.assertIn("대시보드", page)
        self.assertIn("상품관리", page)
        self.assertIn("주문 관리", page)
        self.assertIn("환불 관리", page)
        orders_count_query.neq.assert_called_once_with("status", "cancelled")
        refunds_query.eq.assert_called_once_with("status", "requested")
        revenue_query.in_.assert_called_once_with(
            "status", ["paid", "preparing", "shipped", "delivered"]
        )
        recent_orders_query.limit.assert_called_once_with(5)

    def test_admin_orders_displays_all_orders_with_customer_email(self):
        client, profile_role_query = self.profile_client("admin")
        orders_query = unittest.mock.Mock()
        orders_query.select.return_value = orders_query
        orders_query.order.return_value = orders_query
        orders_query.execute.return_value = SimpleNamespace(
            data=[
                {
                    "id": "order-2",
                    "profile_id": "customer-1",
                    "order_number": "VF-ORDER-2",
                    "total_amount": 25000,
                    "status": "delivered",
                    "created_at": "2026-12-30T12:15:00+00:00",
                },
                {
                    "id": "order-1",
                    "profile_id": "customer-1",
                    "order_number": "VF-ORDER-1",
                    "total_amount": 12000,
                    "status": "paid",
                    "created_at": "2026-12-29T10:30:00+00:00",
                },
            ]
        )
        customer_profiles_query = unittest.mock.Mock()
        customer_profiles_query.select.return_value = customer_profiles_query
        customer_profiles_query.in_.return_value = customer_profiles_query
        customer_profiles_query.execute.return_value = SimpleNamespace(
            data=[{"id": "customer-1", "email": "customer@example.com"}]
        )
        table_queries = {
            "orders": iter([orders_query]),
            "profiles": iter([profile_role_query, customer_profiles_query]),
        }
        client.table = lambda table_name: next(table_queries[table_name])
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            response = self.client.get("/admin/orders")

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("주문일시", page)
        self.assertIn("고객 이메일", page)
        self.assertIn("25,000원", page)
        self.assertIn("배송완료", page)
        self.assertIn("다음 단계로", page)
        self.assertIn('data-status-url="/admin/orders/order-1/status"', page)
        self.assertIn('data-detail-url="/admin/orders/order-1"', page)
        self.assertIn("customer@example.com", page)
        self.assertLess(page.index("VF-ORDER-2"), page.index("VF-ORDER-1"))
        self.assertIn('href="/admin/orders"', page)
        orders_query.select.assert_called_once_with(
            "id, profile_id, order_number, total_amount, status, created_at"
        )
        orders_query.order.assert_called_once_with("created_at", desc=True)
        customer_profiles_query.in_.assert_called_once_with("id", ["customer-1"])

    def test_admin_refunds_displays_requested_refunds(self):
        client, profile_role_query = self.profile_client("admin")
        refunds_query = unittest.mock.Mock()
        refunds_query.select.return_value = refunds_query
        refunds_query.eq.return_value = refunds_query
        refunds_query.order.return_value = refunds_query
        refunds_query.execute.return_value = SimpleNamespace(
            data=[
                {
                    "id": "refund-1",
                    "category": "상품불량",
                    "reason": "봉제선이 풀려 있습니다.",
                    "created_at": "2026-12-30T12:15:00+00:00",
                    "orders": {
                        "order_number": "VF-ORDER-1",
                        "total_amount": 25000,
                    },
                }
            ]
        )
        client.table = lambda table_name: (
            profile_role_query if table_name == "profiles" else refunds_query
        )
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            response = self.client.get("/admin/refunds")

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        for expected in (
            "환불 관리",
            "주문번호",
            "신청 사유",
            "신청일시",
            "주문 금액",
            "VF-ORDER-1",
            "상품불량",
            "봉제선이 풀려 있습니다.",
            "2026-12-30 12:15",
            "25,000원",
            'data-approve-url="/admin/refunds/refund-1/approve"',
        ):
            self.assertIn(expected, page)
        self.assertNotIn("거절", page)
        self.assertNotIn("nav-tabs", page)
        refunds_query.select.assert_called_once_with(
            "id, category, reason, created_at, "
            "orders!refunds_order_id_fkey(order_number, total_amount)"
        )
        refunds_query.eq.assert_called_once_with("status", "requested")
        refunds_query.order.assert_called_once_with("created_at", desc=True)

    def test_admin_refund_approve_uses_trusted_client_and_returns_success(self):
        client, profile_role_query = self.profile_client("admin")
        self.set_session_user()
        trusted_client = unittest.mock.Mock()
        trusted_client.rpc.return_value.execute.return_value = SimpleNamespace(
            data="approved"
        )

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main._trusted_supabase_client",
            return_value=trusted_client,
        ):
            response = self.client.post(
                "/admin/refunds/refund-1/approve",
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json, {"message": "환불이 승인되었습니다"})
        trusted_client.rpc.assert_called_once_with(
            "approve_refund",
            {"p_refund_id": "refund-1"},
        )
        profile_role_query.select.assert_called_once_with("role")

    def test_admin_refund_approve_returns_conflict_for_processed_refund(self):
        client, _ = self.profile_client("admin")
        self.set_session_user()
        trusted_client = unittest.mock.Mock()
        trusted_client.rpc.return_value.execute.return_value = SimpleNamespace(
            data="conflict"
        )

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main._trusted_supabase_client",
            return_value=trusted_client,
        ):
            response = self.client.post(
                "/admin/refunds/refund-1/approve",
            )

        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["error"], "이미 처리된 환불 신청입니다.")

    def test_admin_refund_approve_returns_not_found_for_missing_refund(self):
        client, _ = self.profile_client("admin")
        self.set_session_user()
        trusted_client = unittest.mock.Mock()
        trusted_client.rpc.return_value.execute.return_value = SimpleNamespace(
            data="not_found"
        )

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main._trusted_supabase_client",
            return_value=trusted_client,
        ):
            response = self.client.post(
                "/admin/refunds/missing/approve",
            )

        self.assertEqual(response.status_code, 404)

    def test_admin_refund_approve_surfaces_trusted_client_errors(self):
        client, _ = self.profile_client("admin")
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main._trusted_supabase_client",
            side_effect=RuntimeError("service role is not configured"),
        ):
            response = self.client.post(
                "/admin/refunds/refund-1/approve",
            )

        self.assertEqual(response.status_code, 500)
        self.assertEqual(
            response.json["error"],
            "환불 승인에 실패했습니다. 다시 시도해 주세요.",
        )

    def test_admin_order_detail_displays_order_items_shipping_and_customer(self):
        client, profile_role_query = self.profile_client("admin")
        order_query = unittest.mock.Mock()
        order_query.select.return_value = order_query
        order_query.eq.return_value = order_query
        order_query.limit.return_value = order_query
        order_query.execute.return_value = SimpleNamespace(
            data=[
                {
                    "id": "order-1",
                    "profile_id": "customer-1",
                    "order_number": "VF-ORDER-1",
                    "status": "paid",
                    "total_amount": 23000,
                    "shipping_fee": 3000,
                    "created_at": "2026-12-30T12:15:00+00:00",
                    "shipping_address": "(12345) 서울시 중구 1길",
                    "recipient_name": "홍길동",
                    "recipient_phone": "010-1234-5678",
                    "order_items": [
                        {
                            "product_name": "데일리 니트",
                            "color": "블랙",
                            "size": "M",
                            "quantity": 2,
                            "price": 10000,
                        }
                    ],
                }
            ]
        )
        customer_profile_query = unittest.mock.Mock()
        customer_profile_query.select.return_value = customer_profile_query
        customer_profile_query.eq.return_value = customer_profile_query
        customer_profile_query.limit.return_value = customer_profile_query
        customer_profile_query.execute.return_value = SimpleNamespace(
            data=[
                {
                    "email": "customer@example.com",
                    "created_at": "2026-01-15T08:00:00+00:00",
                }
            ]
        )
        table_queries = {
            "orders": iter([order_query]),
            "profiles": iter([profile_role_query, customer_profile_query]),
        }
        client.table = lambda table_name: next(table_queries[table_name])
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            response = self.client.get("/admin/orders/order-1")

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        for expected in (
            "VF-ORDER-1",
            "데일리 니트",
            "블랙",
            "M",
            ">2<",
            "10,000원",
            "홍길동",
            "010-1234-5678",
            "(12345) 서울시 중구 1길",
            "customer@example.com",
            "2026-01-15",
            "결제완료",
            'data-status-url="/admin/orders/order-1/status"',
            'data-next-status="preparing"',
        ):
            self.assertIn(expected, page)
        self.assertIn(
            "order_items(product_name, color, size, quantity, price)",
            order_query.select.call_args.args[0],
        )
        order_query.eq.assert_called_once_with("id", "order-1")
        customer_profile_query.eq.assert_called_once_with("id", "customer-1")

    def test_admin_order_detail_returns_not_found_for_missing_order(self):
        client, profile_role_query = self.profile_client("admin")
        order_query = unittest.mock.Mock()
        order_query.select.return_value = order_query
        order_query.eq.return_value = order_query
        order_query.limit.return_value = order_query
        order_query.execute.return_value = SimpleNamespace(data=[])
        client.table = lambda table_name: (
            profile_role_query if table_name == "profiles" else order_query
        )
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            response = self.client.get("/admin/orders/missing")

        self.assertEqual(response.status_code, 404)
        self.assertIn("주문을 찾을 수 없습니다.", response.get_data(as_text=True))

    def test_admin_order_status_advances_allowed_transition(self):
        client, orders_query = self.order_status_client(
            "paid", [{"status": "preparing"}]
        )
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            response = self.client.post(
                "/admin/orders/order-1/status",
                json={"status": "preparing"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.json,
            {
                "status": "preparing",
                "status_label": "상품준비중",
                "status_color": "primary",
                "next_status": "shipped",
            },
        )
        orders_query.update.assert_called_once_with({"status": "preparing"})
        self.assertEqual(
            orders_query.eq.call_args_list,
            [
                unittest.mock.call("id", "order-1"),
                unittest.mock.call("id", "order-1"),
                unittest.mock.call("status", "paid"),
            ],
        )

    def test_admin_order_status_rejects_disallowed_transition(self):
        client, orders_query = self.order_status_client("paid")
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            response = self.client.post(
                "/admin/orders/order-1/status",
                json={"status": "shipped"},
            )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json["error"], "잘못된 상태 변경입니다")
        orders_query.update.assert_not_called()

    def test_admin_orders_filters_by_status_order_number_and_email(self):
        client, profile_role_query = self.profile_client("admin")
        customer_profiles_query = unittest.mock.Mock()
        customer_profiles_query.select.return_value = customer_profiles_query
        customer_profiles_query.ilike.return_value = customer_profiles_query
        customer_profiles_query.execute.return_value = SimpleNamespace(
            data=[{"id": "customer-1", "email": "alice@example.com"}]
        )
        orders_query = unittest.mock.Mock()
        orders_query.select.return_value = orders_query
        orders_query.eq.return_value = orders_query
        orders_query.ilike.return_value = orders_query
        orders_query.in_.return_value = orders_query
        orders_query.order.return_value = orders_query
        orders_query.execute.return_value = SimpleNamespace(
            data=[
                {
                    "profile_id": "customer-1",
                    "order_number": "VF-20261230-0001",
                    "total_amount": 25000,
                    "status": "paid",
                    "created_at": "2026-12-30T12:15:00+00:00",
                }
            ]
        )
        table_queries = {
            "orders": iter([orders_query]),
            "profiles": iter([profile_role_query, customer_profiles_query]),
        }
        client.table = lambda table_name: next(table_queries[table_name])
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            response = self.client.get(
                "/admin/orders?status=paid"
                "&order_number=VF-20261230-0001&email=alice%40example.com"
            )

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn('option value="paid" selected', page)
        self.assertIn('value="VF-20261230-0001"', page)
        self.assertIn('value="alice@example.com"', page)
        self.assertIn("VF-20261230-0001", page)
        customer_profiles_query.ilike.assert_called_once_with(
            "email", "%alice@example.com%"
        )
        orders_query.eq.assert_called_once_with("status", "paid")
        orders_query.ilike.assert_called_once_with(
            "order_number", "%VF-20261230-0001%"
        )
        orders_query.in_.assert_called_once_with("profile_id", ["customer-1"])
        orders_query.order.assert_called_once_with("created_at", desc=True)

    def test_admin_products_displays_all_products_and_summed_option_stock(self):
        client, profile_role_query = self.profile_client("admin")
        products_query = unittest.mock.Mock()
        products_query.select.return_value = products_query
        products_query.order.return_value = products_query
        products_query.execute.return_value = SimpleNamespace(
            data=[
                {
                    "id": "product-1",
                    "name": "봄 재킷",
                    "category_id": "category-1",
                    "price": 49000,
                    "is_active": True,
                },
                {
                    "id": "product-2",
                    "name": "품절 셔츠",
                    "category_id": "category-2",
                    "price": 25000,
                    "is_active": False,
                },
            ]
        )
        categories_query = unittest.mock.Mock()
        categories_query.select.return_value = categories_query
        categories_query.execute.return_value = SimpleNamespace(
            data=[
                {"id": "category-1", "name": "아우터"},
                {"id": "category-2", "name": "상의"},
            ]
        )
        options_query = unittest.mock.Mock()
        options_query.select.return_value = options_query
        options_query.execute.return_value = SimpleNamespace(
            data=[
                {"product_id": "product-1", "stock": 2},
                {"product_id": "product-1", "stock": 3},
            ]
        )
        images_query = unittest.mock.Mock()
        images_query.select.return_value = images_query
        images_query.in_.return_value = images_query
        images_query.order.return_value = images_query
        images_query.execute.return_value = SimpleNamespace(
            data=[
                {
                    "product_id": "product-1",
                    "image_url": "https://example.com/jacket.jpg",
                    "is_representative": True,
                    "sort_order": 0,
                }
            ]
        )
        table_queries = {
            "profiles": iter([profile_role_query]),
            "products": iter([products_query]),
            "categories": iter([categories_query]),
            "product_options": iter([options_query]),
            "product_images": iter([images_query]),
        }
        client.table = lambda table_name: next(table_queries[table_name])
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            response = self.client.get("/admin/products")

        self.assertEqual(response.status_code, 200)
        page = response.get_data(as_text=True)
        self.assertIn("봄 재킷", page)
        self.assertIn("아우터", page)
        self.assertIn("49,000원", page)
        self.assertIn("5개", page)
        self.assertIn("품절 셔츠", page)
        self.assertIn("비활성", page)
        self.assertIn("0개", page)
        self.assertIn('href="/admin/products"', page)
        self.assertIn('aria-current="page"', page)
        self.assertIn("신규 상품 등록", page)
        self.assertIn("data-image-url=\"https://example.com/jacket.jpg\"", page)
        self.assertIn(">수정</button>", page)
        self.assertIn(">비활성화</button>", page)
        self.assertIn(">다시 활성화</button>", page)
        self.assertIn("이 상품을 비활성화하시겠습니까?", page)
        self.assertIn(
            "쇼핑몰 메인/상세 페이지에서 더 이상 보이지 않게 됩니다.",
            page,
        )
        products_query.select.assert_called_once_with(
            "id, name, category_id, price, sale_price, description, "
            "thumbnail_url, is_active"
        )
        products_query.order.assert_called_once_with("created_at", desc=True)
        categories_query.select.assert_called_once_with("id, name")
        products_query.eq.assert_not_called()
        options_query.select.assert_called_once_with("product_id, stock")
        images_query.select.assert_called_once_with(
            "product_id, image_url, is_representative, sort_order"
        )

    def test_admin_product_toggle_reverses_active_state(self):
        self.set_session_user()

        for current_is_active in (True, False):
            with self.subTest(current_is_active=current_is_active):
                client, profile_role_query = self.profile_client("admin")
                product_read_query = unittest.mock.Mock()
                product_read_query.select.return_value = product_read_query
                product_read_query.eq.return_value = product_read_query
                product_read_query.limit.return_value = product_read_query
                product_read_query.execute.return_value = SimpleNamespace(
                    data=[
                        {
                            "id": "product-1",
                            "is_active": current_is_active,
                        }
                    ]
                )
                product_update_query = unittest.mock.Mock()
                product_update_query.update.return_value = product_update_query
                product_update_query.eq.return_value = product_update_query
                product_update_query.select.return_value = product_update_query
                product_update_query.execute.return_value = SimpleNamespace(
                    data=[
                        {
                            "id": "product-1",
                            "is_active": not current_is_active,
                        }
                    ]
                )
                product_queries = iter(
                    [product_read_query, product_update_query]
                )
                client.table = lambda table_name: (
                    profile_role_query
                    if table_name == "profiles"
                    else next(product_queries)
                )

                with patch(
                    "app.routes.auth.get_authenticated_supabase_client",
                    return_value=client,
                ), patch(
                    "app.routes.main.get_authenticated_supabase_client",
                    return_value=client,
                ):
                    response = self.client.post(
                        "/admin/products/product-1/toggle",
                        headers={"Accept": "application/json"},
                    )

                self.assertEqual(response.status_code, 200)
                self.assertEqual(
                    response.json["product"]["is_active"],
                    not current_is_active,
                )
                product_read_query.select.assert_called_once_with(
                    "id, is_active"
                )
                product_update_query.update.assert_called_once_with(
                    {"is_active": not current_is_active}
                )
                product_update_query.eq.assert_called_once_with(
                    "id", "product-1"
                )

    def test_admin_product_toggle_returns_not_found_without_updating(self):
        client, profile_role_query = self.profile_client("admin")
        product_query = unittest.mock.Mock()
        product_query.select.return_value = product_query
        product_query.eq.return_value = product_query
        product_query.limit.return_value = product_query
        product_query.execute.return_value = SimpleNamespace(data=[])
        client.table = lambda table_name: (
            profile_role_query if table_name == "profiles" else product_query
        )
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            response = self.client.post(
                "/admin/products/missing/toggle",
                headers={"Accept": "application/json"},
            )

        self.assertEqual(response.status_code, 404)
        self.assertIn("error", response.json)
        product_query.update.assert_not_called()

    def test_admin_product_create_saves_product_and_representative_image(self):
        client, profile_role_query = self.profile_client("admin")
        categories_query = unittest.mock.Mock()
        categories_query.select.return_value = categories_query
        categories_query.eq.return_value = categories_query
        categories_query.limit.return_value = categories_query
        categories_query.execute.return_value = SimpleNamespace(
            data=[{"id": 3, "name": "상의"}]
        )
        products_query = unittest.mock.Mock()
        products_query.insert.return_value = products_query
        products_query.select.return_value = products_query
        products_query.single.return_value = products_query
        products_query.execute.return_value = SimpleNamespace(
            data={
                "id": "product-3",
                "name": "새 셔츠",
                "category_id": 3,
                "price": "25000",
                "sale_price": None,
                "is_active": True,
            }
        )
        table_queries = {
            "profiles": profile_role_query,
            "categories": categories_query,
            "products": products_query,
        }
        client.table = lambda table_name: table_queries[table_name]
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            response = self.client.post(
                "/admin/products",
                data={
                    "name": "새 셔츠",
                    "category_id": "3",
                    "price": "25000",
                    "sale_price": "",
                    "description": "면 소재 셔츠",
                    "image_url": "https://example.com/shirt.jpg",
                },
                headers={"Accept": "application/json"},
            )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.json["product"]["category"], "상의")
        self.assertEqual(response.json["product"]["price_display"], "25,000원")
        products_query.insert.assert_called_once_with(
            {
                "name": "새 셔츠",
                "category_id": 3,
                "price": "25000",
                "sale_price": None,
                "description": "면 소재 셔츠",
                "thumbnail_url": "https://example.com/shirt.jpg",
                "is_active": True,
                "product_images": [
                    {
                        "image_url": "https://example.com/shirt.jpg",
                        "is_representative": True,
                        "sort_order": 0,
                    }
                ],
            }
        )
        categories_query.eq.assert_called_once_with("id", 3)

    def test_admin_product_create_rejects_invalid_prices(self):
        client, profile_role_query = self.profile_client("admin")
        products_query = unittest.mock.Mock()
        categories_query = unittest.mock.Mock()
        table_queries = {
            "profiles": profile_role_query,
            "categories": categories_query,
            "products": products_query,
        }
        client.table = lambda table_name: table_queries[table_name]
        self.set_session_user()

        invalid_prices = (
            {"price": "0", "sale_price": ""},
            {"price": "100", "sale_price": "-1"},
            {"price": "100", "sale_price": "101"},
            {"price": "NaN", "sale_price": ""},
        )
        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            for prices in invalid_prices:
                with self.subTest(prices=prices):
                    response = self.client.post(
                        "/admin/products",
                        data={
                            "name": "새 상품",
                            "category_id": "3",
                            "image_url": "https://example.com/item.jpg",
                            **prices,
                        },
                    )

                    self.assertEqual(response.status_code, 400)
                    self.assertIn("error", response.json)

        categories_query.select.assert_not_called()
        products_query.insert.assert_not_called()

    def test_admin_product_update_updates_product_and_representative_image(self):
        client, profile_role_query = self.profile_client("admin")
        categories_query = unittest.mock.Mock()
        categories_query.select.return_value = categories_query
        categories_query.eq.return_value = categories_query
        categories_query.limit.return_value = categories_query
        categories_query.execute.return_value = SimpleNamespace(
            data=[{"id": 3, "name": "상의"}]
        )
        products_query = unittest.mock.Mock()
        products_query.update.return_value = products_query
        products_query.eq.return_value = products_query
        products_query.select.return_value = products_query
        products_query.execute.return_value = SimpleNamespace(
            data=[
                {
                    "id": "product-1",
                    "name": "수정 셔츠",
                    "category_id": 3,
                    "price": "30000",
                    "sale_price": None,
                }
            ]
        )
        images_query = unittest.mock.Mock()
        images_query.select.return_value = images_query
        images_query.eq.return_value = images_query
        images_query.order.return_value = images_query
        images_query.execute.return_value = SimpleNamespace(
            data=[
                {
                    "id": "image-1",
                    "is_representative": True,
                    "sort_order": 0,
                }
            ]
        )
        images_query.update.return_value = images_query
        table_queries = {
            "profiles": profile_role_query,
            "categories": categories_query,
            "products": products_query,
            "product_images": images_query,
        }
        client.table = lambda table_name: table_queries[table_name]
        self.set_session_user()

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            response = self.client.patch(
                "/admin/products/product-1",
                data={
                    "name": "수정 셔츠",
                    "category_id": "3",
                    "price": "30000",
                    "sale_price": "",
                    "description": "새 설명",
                    "image_url": "https://example.com/new-shirt.jpg",
                },
                headers={"Accept": "application/json"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["product"]["category"], "상의")
        self.assertEqual(response.json["product"]["price_display"], "30,000원")
        self.assertEqual(
            response.json["product"]["image_url"],
            "https://example.com/new-shirt.jpg",
        )
        products_query.update.assert_called_once_with(
            {
                "name": "수정 셔츠",
                "category_id": 3,
                "price": "30000",
                "sale_price": None,
                "description": "새 설명",
                "thumbnail_url": "https://example.com/new-shirt.jpg",
            }
        )
        images_query.update.assert_called_once_with(
            {"image_url": "https://example.com/new-shirt.jpg"}
        )
        images_query.eq.assert_called_with("id", "image-1")

    def test_admin_product_update_rejects_invalid_prices(self):
        client, profile_role_query = self.profile_client("admin")
        categories_query = unittest.mock.Mock()
        products_query = unittest.mock.Mock()
        client.table = lambda table_name: {
            "profiles": profile_role_query,
            "categories": categories_query,
            "products": products_query,
        }[table_name]
        self.set_session_user()
        invalid_prices = (
            {"price": "0", "sale_price": ""},
            {"price": "100", "sale_price": "-1"},
            {"price": "100", "sale_price": "101"},
            {"price": "NaN", "sale_price": ""},
        )

        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ), patch(
            "app.routes.main.get_authenticated_supabase_client",
            return_value=client,
        ):
            for prices in invalid_prices:
                with self.subTest(prices=prices):
                    response = self.client.patch(
                        "/admin/products/product-1",
                        data={
                            "name": "상품",
                            "category_id": "3",
                            "image_url": "https://example.com/item.jpg",
                            **prices,
                        },
                    )

                    self.assertEqual(response.status_code, 400)
                    self.assertIn("error", response.json)

        categories_query.select.assert_not_called()
        products_query.update.assert_not_called()


if __name__ == "__main__":
    unittest.main()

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

    def test_admin_redirects_when_user_id_is_missing(self):
        for path in ("/admin", "/admin/products"):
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
        self.assertIn("주문관리", page)
        self.assertIn("환불관리", page)
        orders_count_query.neq.assert_called_once_with("status", "cancelled")
        refunds_query.eq.assert_called_once_with("status", "requested")
        revenue_query.in_.assert_called_once_with(
            "status", ["paid", "preparing", "shipped", "delivered"]
        )
        recent_orders_query.limit.assert_called_once_with(5)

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
        table_queries = {
            "profiles": iter([profile_role_query]),
            "products": iter([products_query]),
            "categories": iter([categories_query]),
            "product_options": iter([options_query]),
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
        self.assertNotIn("<button", page)
        products_query.select.assert_called_once_with(
            "id, name, category_id, price, is_active"
        )
        products_query.order.assert_called_once_with("created_at", desc=True)
        categories_query.select.assert_called_once_with("id, name")
        products_query.eq.assert_not_called()
        options_query.select.assert_called_once_with("product_id, stock")


if __name__ == "__main__":
    unittest.main()

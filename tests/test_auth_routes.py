import os
import tempfile
import time
import unittest
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from app import create_app
from supabase_auth.errors import AuthApiError


class AuthRoutesTestCase(unittest.TestCase):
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

    def auth_response(self):
        user = SimpleNamespace(id="user-123", email="shopper@example.com")
        auth_session = SimpleNamespace(
            access_token="server-access-token",
            refresh_token="server-refresh-token",
            expires_at=1_900_000_000,
        )
        return SimpleNamespace(user=user, session=auth_session)

    def test_session_dir_falls_back_to_writable_home_directory(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            blocked_parent = os.path.join(temp_dir, "not-a-directory")
            with open(blocked_parent, "w", encoding="utf-8") as file:
                file.write("x")
            fallback_home = os.path.join(temp_dir, "azure-home")
            expected_dir = os.path.join(
                fallback_home, ".vibe-fashion", "sessions"
            )

            with patch.dict(
                os.environ,
                {
                    "SESSION_FILE_DIR": os.path.join(
                        blocked_parent, "sessions"
                    ),
                    "HOME": fallback_home,
                },
            ):
                app = create_app()
                self.assertEqual(app.config["SESSION_FILE_DIR"], expected_dir)
                self.assertTrue(os.path.isdir(expected_dir))

    def test_unconfirmed_login_redirects_with_error_code(self):
        auth_client = SimpleNamespace(
            sign_in_with_password=unittest.mock.Mock(
                side_effect=AuthApiError(
                    "Email not confirmed", 400, "email_not_confirmed"
                )
            )
        )
        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=auth_client),
        ):
            response = self.client.post(
                "/auth/login",
                data={"email": "shopper@example.com", "password": "password123"},
            )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.headers["Location"], "/auth/login?error=email_not_confirmed"
        )
        page = self.client.get(response.headers["Location"])
        self.assertIn("이메일 인증이 완료되지 않았습니다".encode(), page.data)

    def test_email_login_stores_tokens_in_server_session(self):
        auth_client = SimpleNamespace(
            sign_in_with_password=unittest.mock.Mock(
                return_value=self.auth_response()
            )
        )
        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=auth_client),
        ):
            response = self.client.post(
                "/auth/login",
                data={"email": "shopper@example.com", "password": "password123"},
            )

        self.assertEqual(
            response.headers["Location"],
            "/mypage?success=login_success",
        )
        cookie = self.client.get_cookie("session")
        self.assertIsNotNone(cookie)
        self.assertNotIn("server-access-token", cookie.value)
        self.assertNotIn("server-refresh-token", cookie.value)
        with self.client.session_transaction() as auth_session:
            self.assertEqual(auth_session["access_token"], "server-access-token")
            self.assertEqual(auth_session["refresh_token"], "server-refresh-token")

    def test_signup_sets_email_confirmation_redirect(self):
        sign_up = unittest.mock.Mock()
        storage = unittest.mock.Mock()
        storage.get_item.return_value = "signup-verifier"
        auth_client = SimpleNamespace(
            sign_up=sign_up,
            _storage_key="test-auth-key",
            _storage=storage,
        )
        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=auth_client),
        ):
            response = self.client.post(
                "/auth/signup",
                data={
                    "email": "shopper@example.com",
                    "password": "password123",
                    "password_confirm": "password123",
                },
            )

        self.assertEqual(
            response.headers["Location"],
            "/auth/signup-complete?success=verification_email_sent",
        )
        confirm_url = urlsplit(
            sign_up.call_args.args[0]["options"]["email_redirect_to"]
        )
        self.assertEqual(confirm_url.scheme, "https")
        self.assertEqual(confirm_url.netloc, "shop.example")
        self.assertEqual(confirm_url.path, "/auth/confirm")
        state = parse_qs(confirm_url.query)["state"][0]
        self.assertEqual(
            self.app.extensions["auth_pkce_cache"].get(f"auth-pkce:{state}"),
            "signup-verifier",
        )
        with self.client.session_transaction() as auth_session:
            self.assertEqual(
                auth_session["supabase_code_verifier"], "signup-verifier"
            )

    def test_signup_reports_supabase_default_smtp_address_restriction(self):
        sign_up = unittest.mock.Mock(
            side_effect=AuthApiError(
                "Email address not authorized", 403, "email_not_authorized"
            )
        )
        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=SimpleNamespace(sign_up=sign_up)),
        ):
            response = self.client.post(
                "/auth/signup",
                data={
                    "email": "shopper@example.com",
                    "password": "password123",
                    "password_confirm": "password123",
                },
            )

        self.assertEqual(
            response.headers["Location"],
            "/auth/signup?error=email_not_authorized",
        )
        page = self.client.get(response.headers["Location"])
        self.assertIn("Custom SMTP를 설정해 주세요".encode(), page.data)

    def test_auth_forms_render_with_bootstrap_and_korean_alerts(self):
        for path in (
            "/auth/login",
            "/auth/signup",
            "/auth/signup-complete",
            "/auth/forgot-password",
        ):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(b"bootstrap@5.3.3", response.data)
        login_page = self.client.get("/auth/login")
        self.assertIn(
            'href="/auth/microsoft">Microsoft로 로그인</a>'.encode(),
            login_page.data,
        )
        self.assertIn('href="/auth/kakao"'.encode(), login_page.data)
        self.assertIn("bi-chat-fill".encode(), login_page.data)
        self.assertIn("#FEE500".encode(), login_page.data)
        self.assertIn("bootstrap-icons@1.11.3".encode(), login_page.data)
        signup_complete = self.client.get("/auth/signup-complete")
        self.assertIn("스팸함을 확인해 주세요".encode(), signup_complete.data)

        with self.client.session_transaction() as auth_session:
            auth_session["user_id"] = "user-123"
            auth_session["access_token"] = "server-access-token"
        reset_form = self.client.get("/auth/reset-password")
        self.assertEqual(reset_form.status_code, 200)
        self.assertIn("새 비밀번호 설정".encode(), reset_form.data)

        login_page = self.client.get("/auth/login?error=email_not_confirmed")
        self.assertIn("이메일 인증이 완료되지 않았습니다".encode(), login_page.data)

    def test_forgot_password_requests_reset_link(self):
        reset_email = unittest.mock.Mock()
        storage = unittest.mock.Mock()
        storage.get_item.return_value = "recovery-verifier/PASSWORD_RECOVERY"
        auth_client = SimpleNamespace(
            reset_password_for_email=reset_email,
            _storage_key="test-auth-key",
            _storage=storage,
        )
        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=auth_client),
        ):
            response = self.client.post(
                "/auth/forgot-password",
                data={"email": "shopper@example.com"},
            )

        self.assertEqual(
            response.headers["Location"],
            "/auth/forgot-password?success=recovery_email_sent",
        )
        reset_url = urlsplit(
            reset_email.call_args.kwargs["options"]["redirect_to"]
        )
        self.assertEqual(reset_url.path, "/auth/reset-password")
        state = parse_qs(reset_url.query)["state"][0]
        self.assertEqual(
            self.app.extensions["auth_pkce_cache"].get(f"auth-pkce:{state}"),
            "recovery-verifier/PASSWORD_RECOVERY",
        )
        with self.client.session_transaction() as auth_session:
            self.assertEqual(
                auth_session["supabase_code_verifier"],
                "recovery-verifier/PASSWORD_RECOVERY",
            )

    def test_confirmation_saves_server_session_and_redirects_to_mypage(self):
        auth_client = SimpleNamespace(
            verify_otp=unittest.mock.Mock(return_value=self.auth_response())
        )
        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=auth_client),
        ):
            response = self.client.get(
                "/auth/confirm?token_hash=one-time-token&type=email"
            )

        self.assertEqual(
            response.headers["Location"], "/mypage?success=email_confirmed"
        )
        cookie = self.client.get_cookie("session")
        self.assertIsNotNone(cookie)
        self.assertNotIn("server-access-token", cookie.value)
        self.assertNotIn("server-refresh-token", cookie.value)
        set_cookie = response.headers["Set-Cookie"]
        self.assertIn("HttpOnly", set_cookie)
        self.assertIn("SameSite=Lax", set_cookie)
        self.assertIn("Secure", set_cookie)
        with self.client.session_transaction() as auth_session:
            self.assertEqual(auth_session["user_id"], "user-123")
            self.assertEqual(auth_session["access_token"], "server-access-token")
        self.assertEqual(
            auth_client.verify_otp.call_args.args[0],
            {"token_hash": "one-time-token", "type": "email"},
        )
        profile_query = unittest.mock.Mock()
        profile_query.select.return_value = profile_query
        profile_query.eq.return_value = profile_query
        profile_query.limit.return_value = profile_query
        profile_query.order.return_value = profile_query
        profile_query.execute.return_value = SimpleNamespace(data=[])
        profile_client = SimpleNamespace(
            table=unittest.mock.Mock(return_value=profile_query)
        )
        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=profile_client,
        ):
            mypage = self.client.get(response.headers["Location"])
        self.assertEqual(mypage.status_code, 200)
        self.assertIn(b"shopper@example.com", mypage.data)

    def test_confirmation_exchanges_pkce_code_without_browser_session(self):
        storage = unittest.mock.Mock()
        auth_client = SimpleNamespace(
            _storage_key="test-auth-key",
            _storage=storage,
            exchange_code_for_session=unittest.mock.Mock(
                return_value=self.auth_response()
            ),
        )
        self.app.extensions["auth_pkce_cache"].set(
            "auth-pkce:email-state",
            "signup-verifier",
            timeout=3600,
        )

        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=auth_client),
        ):
            response = self.client.get(
                "/auth/confirm?code=one-time-auth-code&state=email-state"
            )

        self.assertEqual(
            response.headers["Location"], "/mypage?success=email_confirmed"
        )
        storage.set_item.assert_called_once_with(
            "test-auth-key-code-verifier", "signup-verifier"
        )
        auth_client.exchange_code_for_session.assert_called_once_with(
            {"auth_code": "one-time-auth-code"}
        )
        with self.client.session_transaction() as auth_session:
            self.assertEqual(auth_session["user_id"], "user-123")
            self.assertNotIn("supabase_code_verifier", auth_session)

    def test_microsoft_login_starts_azure_oauth_with_email_scope(self):
        storage = unittest.mock.Mock()
        storage.get_item.return_value = "microsoft-verifier"
        sign_in = unittest.mock.Mock(
            return_value=SimpleNamespace(
                url="https://project.example/auth/v1/authorize?provider=azure"
            )
        )
        auth_client = SimpleNamespace(
            sign_in_with_oauth=sign_in,
            _storage_key="test-auth-key",
            _storage=storage,
        )

        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=auth_client),
        ):
            response = self.client.get("/auth/microsoft")

        self.assertEqual(
            response.headers["Location"],
            "https://project.example/auth/v1/authorize?provider=azure",
        )
        self.assertEqual(
            sign_in.call_args.args[0],
            {
                "provider": "azure",
                "options": {
                    "redirect_to": "https://shop.example/auth/callback",
                    "scopes": "email",
                },
            },
        )
        with self.client.session_transaction() as auth_session:
            self.assertEqual(
                auth_session["supabase_code_verifier"],
                "microsoft-verifier",
            )

    def test_kakao_login_starts_kakao_oauth_and_stores_pkce_verifier(self):
        storage = unittest.mock.Mock()
        storage.get_item.return_value = "kakao-verifier"
        sign_in = unittest.mock.Mock(
            return_value=SimpleNamespace(
                url="https://project.example/auth/v1/authorize?provider=kakao"
            )
        )
        auth_client = SimpleNamespace(
            sign_in_with_oauth=sign_in,
            _storage_key="test-auth-key",
            _storage=storage,
        )

        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=auth_client),
        ):
            response = self.client.get("/auth/kakao")

        self.assertEqual(
            response.headers["Location"],
            "https://project.example/auth/v1/authorize?provider=kakao",
        )
        self.assertEqual(
            sign_in.call_args.args[0],
            {
                "provider": "kakao",
                "options": {
                    "redirect_to": "https://shop.example/auth/callback",
                },
            },
        )
        with self.client.session_transaction() as auth_session:
            self.assertEqual(auth_session["supabase_code_verifier"], "kakao-verifier")

    def test_social_callback_exchanges_code_and_saves_user_session(self):
        storage = unittest.mock.Mock()
        auth_client = SimpleNamespace(
            _storage_key="test-auth-key",
            _storage=storage,
            exchange_code_for_session=unittest.mock.Mock(
                return_value=self.auth_response()
            ),
        )
        with self.client.session_transaction() as auth_session:
            auth_session["supabase_code_verifier"] = "microsoft-verifier"

        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=auth_client),
        ):
            response = self.client.get("/auth/callback?code=social-auth-code")

        self.assertEqual(response.headers["Location"], "/mypage")
        storage.set_item.assert_called_once_with(
            "test-auth-key-code-verifier",
            "microsoft-verifier",
        )
        auth_client.exchange_code_for_session.assert_called_once_with(
            {"auth_code": "social-auth-code"}
        )
        with self.client.session_transaction() as auth_session:
            self.assertEqual(auth_session["user_id"], "user-123")
            self.assertEqual(auth_session["user_email"], "shopper@example.com")

    def test_social_callback_failure_redirects_to_login_error(self):
        response = self.client.get("/auth/callback?error=access_denied")

        self.assertEqual(
            response.headers["Location"],
            "/auth/login?error=callback_failed",
        )

    def test_social_callback_explains_missing_provider_email(self):
        response = self.client.get(
            "/auth/callback?error=server_error"
            "&error_code=unexpected_failure"
            "&error_description=Error+getting+user+email+from+external+provider"
        )

        self.assertEqual(
            response.headers["Location"],
            "/auth/login?error=provider_email_missing",
        )
        login_page = self.client.get(response.headers["Location"])
        self.assertIn("email 선택 클레임".encode(), login_page.data)

    def test_expired_confirmation_link_prompts_user_to_open_latest_email(self):
        response = self.client.get(
            "/auth/confirm?error=access_denied&error_code=otp_expired"
        )

        self.assertEqual(
            response.headers["Location"],
            "/auth/login?error=confirmation_failed",
        )
        login_page = self.client.get(response.headers["Location"])
        self.assertIn("가장 최근에 받은 인증 메일".encode(), login_page.data)

    def test_pkce_confirmation_without_state_returns_actionable_error(self):
        response = self.client.get("/auth/confirm?code=one-time-auth-code")

        self.assertEqual(
            response.headers["Location"],
            "/auth/login?error=confirmation_session_missing",
        )
        login_page = self.client.get(response.headers["Location"])
        self.assertIn("최신 인증 메일".encode(), login_page.data)

    def test_password_recovery_verifies_token_then_updates_password(self):
        auth_client = SimpleNamespace(
            verify_otp=unittest.mock.Mock(return_value=self.auth_response()),
            set_session=unittest.mock.Mock(),
            update_user=unittest.mock.Mock(),
        )
        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=auth_client),
        ):
            verified = self.client.get(
                "/auth/reset-password?token_hash=recovery-token&type=recovery"
            )
            self.assertEqual(
                verified.headers["Location"],
                "/auth/reset-password?success=recovery_verified",
            )
            updated = self.client.post(
                "/auth/reset-password",
                data={
                    "password": "new-password123",
                    "password_confirm": "new-password123",
                },
            )

        self.assertEqual(
            updated.headers["Location"],
            "/auth/login?success=password_reset_success",
        )
        auth_client.set_session.assert_called_once_with(
            "server-access-token", "server-refresh-token"
        )
        auth_client.update_user.assert_called_once_with(
            {"password": "new-password123"}
        )

    def test_password_recovery_exchanges_pkce_code_then_updates_password(self):
        storage = unittest.mock.Mock()
        auth_client = SimpleNamespace(
            _storage_key="test-auth-key",
            _storage=storage,
            exchange_code_for_session=unittest.mock.Mock(
                return_value=self.auth_response()
            ),
            set_session=unittest.mock.Mock(),
            update_user=unittest.mock.Mock(),
        )
        self.app.extensions["auth_pkce_cache"].set(
            "auth-pkce:recovery-state",
            "recovery-verifier/PASSWORD_RECOVERY",
            timeout=3600,
        )

        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=auth_client),
        ):
            verified = self.client.get(
                "/auth/reset-password?code=one-time-auth-code&state=recovery-state"
            )
            updated = self.client.post(
                "/auth/reset-password",
                data={
                    "password": "new-password123",
                    "password_confirm": "new-password123",
                },
            )

        self.assertEqual(
            verified.headers["Location"],
            "/auth/reset-password?success=recovery_verified",
        )
        self.assertEqual(
            updated.headers["Location"],
            "/auth/login?success=password_reset_success",
        )
        auth_client.exchange_code_for_session.assert_called_once_with(
            {"auth_code": "one-time-auth-code"}
        )
        auth_client.update_user.assert_called_once_with(
            {"password": "new-password123"}
        )

    def test_mypage_requires_session_user_id(self):
        response = self.client.get("/mypage")

        self.assertEqual(
            response.headers["Location"], "/auth/login?error=login_required"
        )

    def test_mypage_displays_profile_and_empty_order_tabs(self):
        profile = {
            "full_name": "홍길동",
            "email": "shopper@example.com",
            "phone": "010-1234-5678",
        }
        profile_query = unittest.mock.Mock()
        profile_query.select.return_value = profile_query
        profile_query.eq.return_value = profile_query
        profile_query.limit.return_value = profile_query
        profile_query.execute.return_value = SimpleNamespace(data=[profile])
        orders_query = unittest.mock.Mock()
        orders_query.select.return_value = orders_query
        orders_query.eq.return_value = orders_query
        orders_query.order.return_value = orders_query
        orders_query.execute.return_value = SimpleNamespace(data=[])
        refunds_query = unittest.mock.Mock()
        refunds_query.select.return_value = refunds_query
        refunds_query.eq.return_value = refunds_query
        refunds_query.order.return_value = refunds_query
        refunds_query.execute.return_value = SimpleNamespace(data=[])
        client = SimpleNamespace(
            table=unittest.mock.Mock(
                side_effect=lambda table_name: {
                    "profiles": profile_query,
                    "orders": orders_query,
                    "refunds": refunds_query,
                }[table_name]
            )
        )
        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ):
            with self.client.session_transaction() as auth_session:
                auth_session["user_id"] = "user-123"
                auth_session["user_email"] = "shopper@example.com"
                auth_session["has_password_auth"] = True
            response = self.client.get("/mypage")

        self.assertEqual(response.status_code, 200)
        self.assertIn("홍길동".encode(), response.data)
        self.assertIn("shopper@example.com".encode(), response.data)
        self.assertIn("010-1234-5678".encode(), response.data)
        self.assertIn("아직 주문 내역이 없습니다".encode(), response.data)
        self.assertIn("아직 환불 내역이 없습니다".encode(), response.data)
        self.assertIn("비밀번호 변경".encode(), response.data)
        self.assertIn('class="form-control" id="current_password"'.encode(), response.data)
        profile_query.select.assert_called_once_with("full_name, email, phone")
        profile_query.eq.assert_called_once_with("id", "user-123")
        orders_query.select.assert_called_once_with(
            "id, order_number, status, total_amount, shipping_fee, created_at"
        )
        orders_query.eq.assert_called_once_with("profile_id", "user-123")
        orders_query.order.assert_called_once_with("created_at", desc=True)
        refunds_query.select.assert_called_once_with(
            "id, order_id, amount, status, created_at, "
            "orders!refunds_order_id_fkey(order_number)"
        )
        refunds_query.eq.assert_called_once_with("profile_id", "user-123")
        refunds_query.order.assert_called_once_with("created_at", desc=True)

    def test_mypage_displays_orders_for_the_signed_in_user(self):
        profile_query = unittest.mock.Mock()
        profile_query.select.return_value = profile_query
        profile_query.eq.return_value = profile_query
        profile_query.limit.return_value = profile_query
        profile_query.execute.return_value = SimpleNamespace(data=[])
        orders_query = unittest.mock.Mock()
        orders_query.select.return_value = orders_query
        orders_query.eq.return_value = orders_query
        orders_query.order.return_value = orders_query
        orders_query.execute.return_value = SimpleNamespace(
            data=[
                {
                    "id": "order-1",
                    "order_number": "VF-ORDER-1",
                    "status": "paid",
                    "total_amount": 42800,
                    "shipping_fee": 3000,
                    "created_at": "2026-12-29T10:30:00+00:00",
                },
                {
                    "id": "order-2",
                    "order_number": "VF-ORDER-2",
                    "status": "pending",
                    "total_amount": 12000,
                    "shipping_fee": 3000,
                    "created_at": "2026-12-28T10:30:00+00:00",
                },
                {
                    "id": "order-3",
                    "order_number": "VF-ORDER-3",
                    "status": "delivered",
                    "total_amount": 20000,
                    "shipping_fee": 3000,
                    "created_at": "2026-12-27T10:30:00+00:00",
                },
                {
                    "id": "order-4",
                    "order_number": "VF-ORDER-4",
                    "status": "cancelled",
                    "total_amount": 0,
                    "shipping_fee": 0,
                    "created_at": "2026-12-26T10:30:00+00:00",
                },
                {
                    "id": "order-5",
                    "order_number": "VF-ORDER-5",
                    "status": "pending",
                    "total_amount": 19900,
                    "shipping_fee": 3000,
                    "created_at": "2026-12-25T10:30:00+00:00",
                },
                {
                    "id": "order-6",
                    "order_number": "VF-ORDER-6",
                    "status": "pending",
                    "total_amount": 0,
                    "shipping_fee": 0,
                    "created_at": "2026-12-24T10:30:00+00:00",
                },
            ]
        )
        order_items_query = unittest.mock.Mock()
        order_items_query.select.return_value = order_items_query
        order_items_query.in_.return_value = order_items_query
        order_items_query.execute.return_value = SimpleNamespace(
            data=[
                {
                    "order_id": "order-1",
                    "product_name": "베이직 크롭 티셔츠",
                    "color": "블랙",
                    "size": "S",
                    "quantity": 2,
                    "price": 19900,
                },
                {
                    "order_id": "order-2",
                    "product_name": "결제대기 상품",
                    "color": "블랙",
                    "size": "M",
                    "quantity": 1,
                    "price": 9000,
                },
                {
                    "order_id": "order-3",
                    "product_name": "배송 완료 상품",
                    "color": "베이지",
                    "size": "M",
                    "quantity": 1,
                    "price": 20000,
                },
                {
                    "order_id": "order-5",
                    "product_name": "이전 방식 주문 상품",
                    "color": "베이지",
                    "size": "M",
                    "quantity": 1,
                    "price": 19900,
                },
            ]
        )
        refunds_query = unittest.mock.Mock()
        refunds_query.select.return_value = refunds_query
        refunds_query.eq.return_value = refunds_query
        refunds_query.order.return_value = refunds_query
        refunds_query.execute.return_value = SimpleNamespace(
            data=[
                {
                    "id": "refund-1",
                    "order_id": "order-1",
                    "amount": 19900,
                    "status": "requested",
                    "created_at": "2026-12-29T11:00:00+00:00",
                    "orders": {"order_number": "VF-ORDER-1"},
                },
                {
                    "id": "refund-2",
                    "order_id": "order-3",
                    "amount": 20000,
                    "status": "approved",
                    "created_at": "2026-12-28T11:00:00+00:00",
                    "orders": {"order_number": "VF-ORDER-3"},
                },
                {
                    "id": "refund-3",
                    "order_id": "order-2",
                    "amount": 12000,
                    "status": "rejected",
                    "created_at": "2026-12-27T11:00:00+00:00",
                    "orders": {"order_number": "VF-ORDER-2"},
                },
            ]
        )
        client = SimpleNamespace(
            table=unittest.mock.Mock(
                side_effect=lambda table_name: {
                    "profiles": profile_query,
                    "orders": orders_query,
                    "order_items": order_items_query,
                    "refunds": refunds_query,
                }[table_name]
            )
        )
        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ):
            with self.client.session_transaction() as auth_session:
                auth_session["user_id"] = "user-123"
            response = self.client.get("/mypage")

        self.assertEqual(response.status_code, 200)
        self.assertIn("VF-ORDER-1".encode(), response.data)
        self.assertIn("VF-ORDER-2".encode(), response.data)
        self.assertIn("VF-ORDER-3".encode(), response.data)
        self.assertIn("결제완료".encode(), response.data)
        self.assertIn("결제대기".encode(), response.data)
        self.assertIn("배송완료".encode(), response.data)
        self.assertIn(
            '<span class="badge text-bg-danger" data-order-status="cancelled">주문취소</span>'.encode(),
            response.data,
        )
        self.assertIn(
            '<span class="badge text-bg-secondary" data-order-status="pending">결제대기</span>'.encode(),
            response.data,
        )
        self.assertIn(b'href="/payment/checkout/order-2"', response.data)
        self.assertNotIn(b'href="/payment/checkout/order-1"', response.data)
        self.assertNotIn(b'href="/payment/checkout/order-3"', response.data)
        self.assertNotIn(b'href="/payment/checkout/order-4"', response.data)
        self.assertNotIn(b'href="/payment/checkout/order-5"', response.data)
        self.assertNotIn(b'href="/payment/checkout/order-6"', response.data)
        self.assertIn("이전 방식으로 저장된 주문입니다.".encode(), response.data)
        self.assertIn(b'href="/cart">', response.data)
        self.assertIn("이 주문은 결제를 진행할 수 없습니다.".encode(), response.data)
        self.assertIn("42,800원".encode(), response.data)
        self.assertIn("23,000원".encode(), response.data)
        self.assertIn("금액 확인 필요".encode(), response.data)
        self.assertIn("베이직 크롭 티셔츠".encode(), response.data)
        self.assertIn("블랙 / S · 2개".encode(), response.data)
        self.assertIn("19,900원 × 2개".encode(), response.data)
        self.assertIn('data-refund-order-id="order-3"'.encode(), response.data)
        self.assertNotIn('data-refund-order-id="order-1"'.encode(), response.data)
        self.assertIn("신청일 2026-12-29 11:00".encode(), response.data)
        self.assertIn("검토중".encode(), response.data)
        self.assertIn("승인됨".encode(), response.data)
        self.assertIn("반려됨".encode(), response.data)
        self.assertIn("refund-status-requested".encode(), response.data)
        self.assertIn("text-bg-success".encode(), response.data)
        self.assertIn("text-bg-secondary".encode(), response.data)
        orders_query.eq.assert_called_once_with("profile_id", "user-123")
        orders_query.order.assert_called_once_with("created_at", desc=True)
        order_items_query.in_.assert_called_once_with(
            "order_id",
            ["order-1", "order-2", "order-3", "order-4", "order-5", "order-6"],
        )
        refunds_query.eq.assert_called_once_with("profile_id", "user-123")
        refunds_query.order.assert_called_once_with("created_at", desc=True)

    def test_refund_request_inserts_only_user_fields_then_runs_transaction(self):
        order_query = unittest.mock.Mock()
        order_query.select.return_value = order_query
        order_query.eq.return_value = order_query
        order_query.limit.return_value = order_query
        order_query.execute.return_value = SimpleNamespace(
            data=[{"id": "order-1", "status": "delivered"}]
        )
        refund_query = unittest.mock.Mock()
        refund_query.select.return_value = refund_query
        refund_query.eq.return_value = refund_query
        refund_query.order.return_value = refund_query
        refund_query.limit.return_value = refund_query
        refund_query.insert.return_value = refund_query
        refund_query.execute.side_effect = [
            SimpleNamespace(data=[]),
            SimpleNamespace(
                data=[
                    {
                        "id": "refund-1",
                        "category": "상품불량",
                        "reason": "봉제 불량",
                        "amount": 0,
                        "status": "requested",
                    }
                ]
            ),
        ]
        user_client = SimpleNamespace(
            table=unittest.mock.Mock(
                side_effect=lambda table_name: {
                    "orders": order_query,
                    "refunds": refund_query,
                }[table_name]
            )
        )
        rpc_query = unittest.mock.Mock()
        rpc_query.execute.return_value = SimpleNamespace(
            data=[{"refund_id": "refund-1", "amount": 22900}]
        )
        trusted_client = SimpleNamespace(
            rpc=unittest.mock.Mock(return_value=rpc_query)
        )
        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=user_client,
        ), patch(
            "app.routes.auth.get_trusted_supabase_client",
            return_value=trusted_client,
        ):
            with self.client.session_transaction() as auth_session:
                auth_session["user_id"] = "user-123"
            response = self.client.post(
                "/order/order-1/refund",
                data={"category": "상품불량", "reason": "봉제 불량"},
            )

        self.assertEqual(
            response.headers["Location"],
            "/mypage?success=refund_request_success",
        )
        refund_query.insert.assert_called_once_with(
            {
                "profile_id": "user-123",
                "order_id": "order-1",
                "category": "상품불량",
                "reason": "봉제 불량",
            }
        )
        trusted_client.rpc.assert_called_once_with(
            "process_refund_request",
            {
                "p_order_id": "order-1",
                "p_profile_id": "user-123",
                "p_refund_id": "refund-1",
            },
        )

    def test_refund_request_retries_existing_request_after_transaction_error(self):
        order_query = unittest.mock.Mock()
        order_query.select.return_value = order_query
        order_query.eq.return_value = order_query
        order_query.limit.return_value = order_query
        order_query.execute.return_value = SimpleNamespace(
            data=[{"id": "order-1", "status": "delivered"}]
        )
        refund_query = unittest.mock.Mock()
        refund_query.select.return_value = refund_query
        refund_query.eq.return_value = refund_query
        refund_query.order.return_value = refund_query
        refund_query.limit.return_value = refund_query
        refund_query.insert.return_value = refund_query
        requested_refund = {
            "id": "refund-1",
            "category": "배송오류",
            "reason": "잘못된 주소로 배송됨",
            "amount": 0,
            "status": "requested",
        }
        refund_query.execute.side_effect = [
            SimpleNamespace(data=[]),
            SimpleNamespace(data=[requested_refund]),
            SimpleNamespace(data=[requested_refund]),
        ]
        user_client = SimpleNamespace(
            table=unittest.mock.Mock(
                side_effect=lambda table_name: {
                    "orders": order_query,
                    "refunds": refund_query,
                }[table_name]
            )
        )
        rpc_query = unittest.mock.Mock()
        rpc_query.execute.return_value = SimpleNamespace(
            data=[{"refund_id": "refund-1", "amount": 22900}]
        )
        trusted_client = SimpleNamespace(
            rpc=unittest.mock.Mock(return_value=rpc_query)
        )
        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=user_client,
        ), patch(
            "app.routes.auth.get_trusted_supabase_client",
            side_effect=[RuntimeError("server configuration missing"), trusted_client],
        ):
            with self.client.session_transaction() as auth_session:
                auth_session["user_id"] = "user-123"
            failed_response = self.client.post(
                "/order/order-1/refund",
                data={"category": "배송오류", "reason": "잘못된 주소로 배송됨"},
            )
            retry_response = self.client.post(
                "/order/order-1/refund",
                data={"category": "기타", "reason": "재시도"},
            )

        self.assertEqual(
            failed_response.headers["Location"],
            "/mypage?error=refund_processing_failed",
        )
        self.assertEqual(
            retry_response.headers["Location"],
            "/mypage?success=refund_request_success",
        )
        refund_query.insert.assert_called_once()
        trusted_client.rpc.assert_called_once_with(
            "process_refund_request",
            {
                "p_order_id": "order-1",
                "p_profile_id": "user-123",
                "p_refund_id": "refund-1",
            },
        )

    def test_refund_request_rejects_order_not_delivered(self):
        order_query = unittest.mock.Mock()
        order_query.select.return_value = order_query
        order_query.eq.return_value = order_query
        order_query.limit.return_value = order_query
        order_query.execute.return_value = SimpleNamespace(
            data=[{"id": "order-1", "status": "shipped"}]
        )
        refund_query = unittest.mock.Mock()
        refund_query.select.return_value = refund_query
        refund_query.eq.return_value = refund_query
        refund_query.order.return_value = refund_query
        refund_query.limit.return_value = refund_query
        refund_query.execute.return_value = SimpleNamespace(data=[])
        user_client = SimpleNamespace(
            table=unittest.mock.Mock(
                side_effect=lambda table_name: {
                    "orders": order_query,
                    "refunds": refund_query,
                }[table_name]
            )
        )
        trusted_client = SimpleNamespace(rpc=unittest.mock.Mock())
        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=user_client,
        ), patch(
            "app.routes.auth.get_trusted_supabase_client",
            return_value=trusted_client,
        ):
            with self.client.session_transaction() as auth_session:
                auth_session["user_id"] = "user-123"
            response = self.client.post(
                "/order/order-1/refund",
                data={"category": "기타", "reason": "사유"},
            )

        self.assertEqual(
            response.headers["Location"],
            "/mypage?error=refund_not_available",
        )
        refund_query.insert.assert_not_called()
        trusted_client.rpc.assert_not_called()

    def test_mypage_hides_password_change_for_social_only_users(self):
        query = unittest.mock.Mock()
        query.select.return_value = query
        query.eq.return_value = query
        query.limit.return_value = query
        query.order.return_value = query
        query.execute.return_value = SimpleNamespace(data=[])
        client = SimpleNamespace(table=unittest.mock.Mock(return_value=query))
        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=client,
        ):
            with self.client.session_transaction() as auth_session:
                auth_session["user_id"] = "user-123"
                auth_session["user_email"] = "shopper@example.com"
            response = self.client.get("/mypage")

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("비밀번호 변경".encode(), response.data)
        self.assertNotIn(b'name="current_password"', response.data)

    def test_change_password_verifies_current_password_then_updates(self):
        verification = unittest.mock.Mock(return_value=self.auth_response())
        verify_auth = SimpleNamespace(sign_in_with_password=verification)
        update_user = unittest.mock.Mock()
        set_session = unittest.mock.Mock()
        user_client = SimpleNamespace(
            auth=SimpleNamespace(
                set_session=set_session,
                update_user=update_user,
            )
        )
        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=verify_auth),
        ), patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=user_client,
        ):
            with self.client.session_transaction() as auth_session:
                auth_session["user_id"] = "user-123"
                auth_session["user_email"] = "shopper@example.com"
                auth_session["has_password_auth"] = True
                auth_session["access_token"] = "server-access-token"
                auth_session["refresh_token"] = "server-refresh-token"
            response = self.client.post(
                "/mypage/change-password",
                data={
                    "current_password": "current-pass123",
                    "new_password": "new-password123",
                    "password_confirm": "new-password123",
                },
            )

        self.assertEqual(
            response.headers["Location"],
            "/mypage?success=password_change_success",
        )
        verification.assert_called_once_with(
            {
                "email": "shopper@example.com",
                "password": "current-pass123",
            }
        )
        set_session.assert_called_once_with(
            "server-access-token", "server-refresh-token"
        )
        update_user.assert_called_once_with({"password": "new-password123"})

    def test_change_password_rejects_incorrect_current_password(self):
        verification = unittest.mock.Mock(
            side_effect=AuthApiError(
                "Invalid login credentials", 400, "invalid_credentials"
            )
        )
        update_user = unittest.mock.Mock()
        user_client = SimpleNamespace(
            auth=SimpleNamespace(update_user=update_user)
        )
        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(
                auth=SimpleNamespace(sign_in_with_password=verification)
            ),
        ), patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=user_client,
        ):
            with self.client.session_transaction() as auth_session:
                auth_session["user_id"] = "user-123"
                auth_session["user_email"] = "shopper@example.com"
                auth_session["has_password_auth"] = True
            response = self.client.post(
                "/mypage/change-password",
                data={
                    "current_password": "wrong-pass123",
                    "new_password": "new-password123",
                    "password_confirm": "new-password123",
                },
            )

        self.assertEqual(
            response.headers["Location"],
            "/mypage?error=current_password_incorrect",
        )
        update_user.assert_not_called()

    def test_change_password_rejects_reusing_current_password(self):
        verification = unittest.mock.Mock(return_value=self.auth_response())
        update_user = unittest.mock.Mock()
        user_client = SimpleNamespace(
            auth=SimpleNamespace(update_user=update_user)
        )
        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(
                auth=SimpleNamespace(sign_in_with_password=verification)
            ),
        ), patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=user_client,
        ):
            with self.client.session_transaction() as auth_session:
                auth_session["user_id"] = "user-123"
                auth_session["user_email"] = "shopper@example.com"
                auth_session["has_password_auth"] = True
            response = self.client.post(
                "/mypage/change-password",
                data={
                    "current_password": "current-pass123",
                    "new_password": "current-pass123",
                    "password_confirm": "current-pass123",
                },
            )

        self.assertEqual(
            response.headers["Location"], "/mypage?error=password_unchanged"
        )
        update_user.assert_not_called()

    def test_expired_access_token_refreshes_server_session(self):
        refreshed_session = SimpleNamespace(
            access_token="renewed-access-token",
            refresh_token="renewed-refresh-token",
            expires_at=int(time.time()) + 3600,
        )
        refresh_auth = SimpleNamespace(
            refresh_session=unittest.mock.Mock(
                return_value=SimpleNamespace(session=refreshed_session)
            )
        )
        with self.client.session_transaction() as auth_session:
            auth_session["user_id"] = "user-123"
            auth_session["user_email"] = "shopper@example.com"
            auth_session["access_token"] = "expired-access-token"
            auth_session["refresh_token"] = "old-refresh-token"
            auth_session["expires_at"] = int(time.time()) - 1

        profile_query = unittest.mock.Mock()
        profile_query.select.return_value = profile_query
        profile_query.eq.return_value = profile_query
        profile_query.limit.return_value = profile_query
        profile_query.order.return_value = profile_query
        profile_query.execute.return_value = SimpleNamespace(data=[])
        profile_client = SimpleNamespace(
            table=unittest.mock.Mock(return_value=profile_query)
        )
        with patch(
            "app.routes.auth._supabase_client",
            side_effect=[
                SimpleNamespace(auth=refresh_auth),
                profile_client,
            ],
        ) as create_supabase_client:
            response = self.client.get("/mypage")

        self.assertEqual(response.status_code, 200)
        refresh_auth.refresh_session.assert_called_once_with("old-refresh-token")
        self.assertEqual(
            create_supabase_client.call_args_list[1].args,
            ("renewed-access-token",),
        )
        with self.client.session_transaction() as auth_session:
            self.assertEqual(auth_session["access_token"], "renewed-access-token")
            self.assertEqual(auth_session["refresh_token"], "renewed-refresh-token")

    def test_refresh_failure_clears_session_and_prompts_for_login(self):
        refresh_auth = SimpleNamespace(
            refresh_session=unittest.mock.Mock(
                side_effect=AuthApiError(
                    "Invalid refresh token", 400, "refresh_token_not_found"
                )
            )
        )
        with self.client.session_transaction() as auth_session:
            auth_session["user_id"] = "user-123"
            auth_session["access_token"] = "expired-access-token"
            auth_session["refresh_token"] = "invalid-refresh-token"
            auth_session["expires_at"] = int(time.time()) - 1

        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=refresh_auth),
        ):
            response = self.client.get("/mypage")

        self.assertEqual(
            response.headers["Location"], "/auth/login?error=session_expired"
        )
        login_page = self.client.get(response.headers["Location"])
        self.assertIn("다시 로그인해 주세요".encode(), login_page.data)
        with self.client.session_transaction() as auth_session:
            self.assertNotIn("user_id", auth_session)
            self.assertNotIn("access_token", auth_session)
            self.assertNotIn("refresh_token", auth_session)

    def test_authenticated_supabase_client_uses_publishable_key_and_user_bearer(self):
        with patch("app.routes.auth.create_client") as create_client:
            from app.routes.auth import _supabase_client

            _supabase_client("user-access-jwt")

        args = create_client.call_args.args
        self.assertEqual(args[0], "https://project.example")
        self.assertEqual(args[1], "test-publishable-key")
        self.assertEqual(
            args[2].headers,
            {"Authorization": "Bearer user-access-jwt"},
        )

    def test_homepage_shows_auth_links_for_anonymous_users(self):
        query = unittest.mock.Mock()
        query.select.return_value = query
        query.eq.return_value = query
        query.limit.return_value = query
        query.execute.return_value.data = []
        with patch("app.routes.main.create_client") as create_client:
            create_client.return_value.table.return_value = query
            response = self.client.get("/")

        self.assertIn('href="/auth/login">로그인</a>'.encode(), response.data)
        self.assertIn('href="/auth/signup">회원가입</a>'.encode(), response.data)

        with self.client.session_transaction() as auth_session:
            auth_session["user_id"] = "user-123"
            auth_session["user_email"] = "shopper@example.com"
            auth_session["access_token"] = "server-access-token"
            auth_session["refresh_token"] = "server-refresh-token"
            auth_session["expires_at"] = int(time.time()) + 3600
        with patch("app.routes.main.create_client") as create_client:
            create_client.return_value.table.return_value = query
            signed_in_response = self.client.get("/")

        self.assertIn('href="/mypage">마이페이지</a>'.encode(), signed_in_response.data)
        self.assertIn('href="/auth/logout"'.encode(), signed_in_response.data)
        self.assertIn("로그아웃".encode(), signed_in_response.data)
        self.assertNotIn(
            'href="/auth/login">로그인</a>'.encode(), signed_in_response.data
        )
        profile_query = unittest.mock.Mock()
        profile_query.select.return_value = profile_query
        profile_query.eq.return_value = profile_query
        profile_query.limit.return_value = profile_query
        profile_query.order.return_value = profile_query
        profile_query.execute.return_value = SimpleNamespace(data=[])
        profile_client = SimpleNamespace(
            table=unittest.mock.Mock(return_value=profile_query)
        )
        with patch(
            "app.routes.auth.get_authenticated_supabase_client",
            return_value=profile_client,
        ):
            mypage = self.client.get("/mypage")
        self.assertIn('href="/auth/logout"'.encode(), mypage.data)

    def test_logout_revokes_local_supabase_session_and_clears_flask_session(self):
        auth_client = SimpleNamespace(
            set_session=unittest.mock.Mock(),
            sign_out=unittest.mock.Mock(),
        )
        with self.client.session_transaction() as auth_session:
            auth_session["user_id"] = "user-123"
            auth_session["access_token"] = "server-access-token"
            auth_session["refresh_token"] = "server-refresh-token"

        with patch(
            "app.routes.auth._supabase_client",
            return_value=SimpleNamespace(auth=auth_client),
        ):
            response = self.client.get("/auth/logout")

        self.assertEqual(
            response.headers["Location"],
            "/auth/login?success=logout_success",
        )
        auth_client.set_session.assert_called_once_with(
            "server-access-token", "server-refresh-token"
        )
        auth_client.sign_out.assert_called_once_with({"scope": "local"})
        with self.client.session_transaction() as auth_session:
            self.assertNotIn("user_id", auth_session)
            self.assertNotIn("access_token", auth_session)
            self.assertNotIn("refresh_token", auth_session)


if __name__ == "__main__":
    unittest.main()

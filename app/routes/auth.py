import os
import secrets
import time
from functools import wraps
from typing import Any, Callable, TypeVar, cast

import httpx
from flask import (
    Blueprint,
    abort,
    current_app,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from postgrest.exceptions import APIError
from supabase.lib.client_options import SyncClientOptions
from supabase import create_client
from supabase_auth.errors import AuthApiError, AuthError

from app.order_status import (
    ORDER_STATUS_BADGES,
    REFUND_CATEGORIES,
    REFUND_STATUS_BADGES,
)
from app.order_amounts import order_amounts, won_amount
from app.supabase_clients import get_trusted_supabase_client


auth = Blueprint("auth", __name__)
SITE_URL = os.getenv("SITE_URL", "http://localhost:5000").rstrip("/")
F = TypeVar("F", bound=Callable[..., Any])

ERROR_MESSAGES = {
    "email_not_confirmed": "이메일 인증이 완료되지 않았습니다. 인증 메일을 확인해 주세요.",
    "invalid_credentials": "이메일 또는 비밀번호를 확인해 주세요.",
    "required_fields": "이메일과 비밀번호를 모두 입력해 주세요.",
    "password_fields_required": "현재 비밀번호와 새 비밀번호를 모두 입력해 주세요.",
    "email_required": "이메일을 입력해 주세요.",
    "signup_failed": "회원가입을 완료하지 못했습니다. 입력 정보를 확인해 주세요.",
    "email_already_registered": "이미 가입된 이메일입니다. 로그인해 주세요.",
    "email_not_authorized": "Supabase 기본 메일은 프로젝트 팀에 등록된 주소로만 발송됩니다. 다른 주소로 보내려면 Custom SMTP를 설정해 주세요.",
    "email_send_failed": "인증 메일을 보내지 못했습니다. 잠시 후 다시 시도해 주세요.",
    "confirmation_failed": "인증 링크가 만료되었거나 이미 사용되었습니다. 가장 최근에 받은 인증 메일을 가입을 시작한 같은 브라우저에서 열어 주세요.",
    "confirmation_session_missing": "인증 요청 정보가 만료되었거나 찾을 수 없습니다. 최신 인증 메일을 요청해 주세요.",
    "callback_failed": "소셜 로그인 인증에 실패했습니다. 다시 시도해 주세요.",
    "provider_email_missing": "소셜 계정의 이메일을 Supabase에서 확인하지 못했습니다. Microsoft 로그인이라면 Entra 앱 등록의 Token configuration에서 ID 토큰에 email 선택 클레임을 추가하고, 계정에 이메일 주소가 있는지 확인해 주세요.",
    "login_required": "로그인이 필요한 서비스입니다.",
    "session_expired": "로그인이 만료되었습니다. 계속 이용하려면 다시 로그인해 주세요.",
    "logout_revocation_failed": "브라우저에서는 로그아웃되었습니다. Supabase 세션 폐기에 실패했습니다. 다시 로그인해 주세요.",
    "reset_link_invalid": "비밀번호 재설정 링크가 유효하지 않거나 만료되었습니다.",
    "reset_session_missing": "재설정 요청 정보가 만료되었거나 찾을 수 없습니다. 비밀번호 재설정 메일을 다시 요청해 주세요.",
    "password_mismatch": "비밀번호와 비밀번호 확인이 일치하지 않습니다.",
    "password_too_short": "비밀번호는 8자 이상 입력해 주세요.",
    "password_reset_failed": "비밀번호를 변경하지 못했습니다. 재설정 링크를 다시 요청해 주세요.",
    "password_change_failed": "비밀번호를 변경하지 못했습니다. 잠시 후 다시 시도해 주세요.",
    "current_password_incorrect": "현재 비밀번호가 일치하지 않습니다.",
    "password_unchanged": "새로운 비밀번호가 현재 비밀번호와 동일합니다.",
    "password_change_unavailable": "이메일과 비밀번호로 가입한 계정만 비밀번호를 변경할 수 있습니다.",
    "service_unavailable": "인증 서비스를 사용할 수 없습니다. 잠시 후 다시 시도해 주세요.",
    "refund_order_not_found": "주문을 찾을 수 없거나 환불 신청 권한이 없습니다.",
    "refund_not_available": "배송 완료된 주문만 환불 신청할 수 있습니다.",
    "refund_reason_required": "환불 사유와 상세 내용을 입력해 주세요.",
    "refund_request_failed": "환불 신청을 저장하지 못했습니다. 잠시 후 다시 시도해 주세요.",
    "refund_processing_failed": "환불 신청 처리 중 오류가 발생했습니다. 기존 신청을 다시 제출해 복구해 주세요.",
}
SUCCESS_MESSAGES = {
    "login_success": "로그인되었습니다.",
    "email_confirmed": "이메일 인증이 완료되었습니다.",
    "verification_email_sent": "인증 메일을 보냈습니다. 메일함에서 인증을 완료해 주세요.",
    "recovery_email_sent": "계정이 존재하는 경우 비밀번호 재설정 메일을 보냈습니다.",
    "recovery_verified": "새 비밀번호를 입력해 주세요.",
    "password_reset_success": "비밀번호가 변경되었습니다. 새 비밀번호로 로그인해 주세요.",
    "password_change_success": "비밀번호가 변경되었습니다.",
    "refund_request_success": "환불 신청이 접수되었습니다.",
    "refund_already_requested": "환불 신청이 이미 접수되어 처리 중입니다.",
    "logout_success": "로그아웃되었습니다. 계속 이용하려면 다시 로그인해 주세요.",
}


def _query_alert() -> dict[str, str] | None:
    error_code = request.args.get("error")
    if error_code:
        return {
            "class": "danger",
            "message": ERROR_MESSAGES.get(
                error_code, "요청을 처리하지 못했습니다. 다시 시도해 주세요."
            ),
        }

    success_code = request.args.get("success")
    if success_code:
        return {
            "class": "success",
            "message": SUCCESS_MESSAGES.get(
                success_code, "요청이 성공적으로 처리되었습니다."
            ),
        }
    return None


def _supabase_client(access_token: str | None = None):
    supabase_url = os.getenv("SUPABASE_URL")
    publishable_key = os.getenv("SUPABASE_PUBLISHABLE_KEY")
    if not supabase_url or not publishable_key:
        raise RuntimeError("Supabase 인증 환경 변수가 설정되지 않았습니다.")
    if access_token:
        return create_client(
            supabase_url,
            publishable_key,
            SyncClientOptions(
                headers={"Authorization": f"Bearer {access_token}"},
                auto_refresh_token=False,
            ),
        )
    return create_client(supabase_url, publishable_key)


def _auth_url(endpoint: str, **query_params: str) -> str:
    return f"{SITE_URL}{url_for(endpoint, **query_params)}"


def _store_auth_session(
    response: Any, has_password_auth: bool | None = None
) -> bool:
    user = response.user
    auth_session = response.session
    if user is None or auth_session is None:
        return False

    if has_password_auth is None:
        app_metadata = getattr(user, "app_metadata", None) or {}
        providers = (
            app_metadata.get("providers", [])
            if isinstance(app_metadata, dict)
            else []
        )
        has_password_auth = "email" in providers

    session.clear()
    session["user_id"] = user.id
    session["user_email"] = user.email
    session["has_password_auth"] = has_password_auth
    session["access_token"] = auth_session.access_token
    session["refresh_token"] = auth_session.refresh_token
    session["expires_at"] = auth_session.expires_at
    return True


def get_authenticated_supabase_client() -> Any | None:
    """현재 요청 사용자의 JWT가 적용된 Supabase 클라이언트를 반환합니다."""
    client = getattr(g, "supabase_user_client", None)
    if client is not None:
        return client

    if not session.get("user_id"):
        return None

    access_token = session.get("access_token")
    refresh_token = session.get("refresh_token")
    if not access_token or not refresh_token:
        session.clear()
        return None

    try:
        expires_at = float(session.get("expires_at") or 0)
    except (TypeError, ValueError):
        expires_at = 0

    if expires_at <= time.time() + 30:
        try:
            response = _supabase_client().auth.refresh_session(refresh_token)
        except AuthError:
            current_app.logger.warning("Supabase 세션 갱신에 실패했습니다.")
            session.clear()
            return None

        refreshed_session = response.session
        if (
            refreshed_session is None
            or not refreshed_session.access_token
            or not refreshed_session.refresh_token
        ):
            current_app.logger.warning("Supabase 세션 갱신 응답에 세션이 없습니다.")
            session.clear()
            return None

        access_token = refreshed_session.access_token
        session["access_token"] = access_token
        session["refresh_token"] = refreshed_session.refresh_token
        session["expires_at"] = refreshed_session.expires_at

    client = _supabase_client(access_token)
    g.supabase_user_client = client
    return client


def _store_pkce_verifier(client: Any, state: str | None = None) -> None:
    auth_client = client.auth
    verifier_key = f"{auth_client._storage_key}-code-verifier"
    verifier = auth_client._storage.get_item(verifier_key)
    if verifier:
        if state:
            cache = current_app.extensions["auth_pkce_cache"]
            if not cache.set(f"auth-pkce:{state}", verifier, timeout=3600):
                raise RuntimeError("PKCE 검증기를 서버 캐시에 저장하지 못했습니다.")
        session["supabase_code_verifier"] = verifier


def _exchange_pkce_code(code: str, state: str) -> Any | None:
    cache_key = f"auth-pkce:{state}" if state else ""
    cache = current_app.extensions["auth_pkce_cache"]
    verifier = cache.get(cache_key) if cache_key else None
    verifier = verifier or session.get("supabase_code_verifier")
    if not verifier:
        return None

    client = _supabase_client()
    auth_client = client.auth
    verifier_key = f"{auth_client._storage_key}-code-verifier"
    auth_client._storage.set_item(verifier_key, verifier)
    response = auth_client.exchange_code_for_session({"auth_code": code})
    if cache_key:
        cache.delete(cache_key)
    session.pop("supabase_code_verifier", None)
    return response


def _auth_error_code(error: AuthError) -> str:
    return str(error.code or "")


def login_required(view: F) -> F:
    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        if not session.get("user_id"):
            return redirect(url_for("auth.login", error="login_required"))
        try:
            if get_authenticated_supabase_client() is None:
                return redirect(url_for("auth.login", error="session_expired"))
        except RuntimeError:
            current_app.logger.exception("Supabase 인증 설정을 확인할 수 없습니다.")
            return redirect(url_for("auth.login", error="service_unavailable"))
        return view(*args, **kwargs)

    return cast(F, wrapped)


def admin_required(view: F) -> F:
    @wraps(view)
    def wrapped(*args: Any, **kwargs: Any) -> Any:
        if not session.get("user_id"):
            return redirect(url_for("auth.login", error="login_required"))

        client = get_authenticated_supabase_client()
        if client is None:
            return redirect(url_for("auth.login", error="session_expired"))

        response = (
            client.table("profiles")
            .select("role")
            .eq("id", session["user_id"])
            .limit(1)
            .execute()
        )
        profiles = response.data or []
        if not profiles or profiles[0].get("role") != "admin":
            abort(403)

        return view(*args, **kwargs)

    return cast(F, wrapped)


@auth.route("/auth/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("auth/login.html", alert=_query_alert())

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    if not email or not password:
        return redirect(url_for("auth.login", error="required_fields"))

    try:
        response = _supabase_client().auth.sign_in_with_password(
            {"email": email, "password": password}
        )
    except AuthApiError as error:
        code = _auth_error_code(error)
        if code == "email_not_confirmed":
            return redirect(url_for("auth.login", error="email_not_confirmed"))
        return redirect(url_for("auth.login", error="invalid_credentials"))
    except RuntimeError:
        current_app.logger.exception("Supabase 로그인 설정을 확인할 수 없습니다.")
        return redirect(url_for("auth.login", error="service_unavailable"))

    if not _store_auth_session(response, has_password_auth=True):
        return redirect(url_for("auth.login", error="invalid_credentials"))
    return redirect(url_for("auth.mypage", success="login_success"))


@auth.route("/auth/signup", methods=["GET", "POST"])
def signup():
    if request.method == "GET":
        return render_template("auth/signup.html", alert=_query_alert())

    email = request.form.get("email", "").strip().lower()
    password = request.form.get("password", "")
    password_confirm = request.form.get("password_confirm", "")
    if not email or not password or not password_confirm:
        return redirect(url_for("auth.signup", error="required_fields"))
    if password != password_confirm:
        return redirect(url_for("auth.signup", error="password_mismatch"))
    if len(password) < 8:
        return redirect(url_for("auth.signup", error="password_too_short"))

    state = secrets.token_urlsafe(32)
    try:
        client = _supabase_client()
        client.auth.sign_up(
            {
                "email": email,
                "password": password,
                "options": {
                    "email_redirect_to": _auth_url(
                        "auth.confirm", state=state
                    ),
                },
            }
        )
        _store_pkce_verifier(client, state)
    except AuthApiError as error:
        code = _auth_error_code(error)
        current_app.logger.warning(
            "Supabase 회원가입 실패 (code=%s, status=%s)",
            code or "unknown",
            error.status,
        )
        if "email address not authorized" in error.message.casefold():
            error_code = "email_not_authorized"
        elif code in {"user_already_exists", "email_exists"}:
            error_code = "email_already_registered"
        else:
            error_code = "signup_failed"
        return redirect(url_for("auth.signup", error=error_code))
    except RuntimeError:
        current_app.logger.exception("Supabase 회원가입 설정을 확인할 수 없습니다.")
        return redirect(url_for("auth.signup", error="service_unavailable"))

    return redirect(
        url_for("auth.signup_complete", success="verification_email_sent")
    )


@auth.route("/auth/signup-complete")
def signup_complete():
    alert = _query_alert() or {
        "class": "success",
        "message": SUCCESS_MESSAGES["verification_email_sent"],
    }
    return render_template("auth/signup_complete.html", alert=alert)


@auth.route("/auth/confirm")
def confirm():
    token_hash = request.args.get("token_hash", "").strip()
    code = request.args.get("code", "").strip()
    state = request.args.get("state", "").strip()
    otp_type = request.args.get("type", "signup")
    if request.args.get("error"):
        return redirect(url_for("auth.login", error="confirmation_failed"))

    try:
        if token_hash and otp_type in {"signup", "email"}:
            response = _supabase_client().auth.verify_otp(
                {"token_hash": token_hash, "type": otp_type}
            )
        elif code:
            response = _exchange_pkce_code(code, state)
        else:
            return redirect(url_for("auth.login", error="confirmation_failed"))
    except AuthApiError:
        return redirect(url_for("auth.login", error="confirmation_failed"))
    except RuntimeError:
        current_app.logger.exception("Supabase 이메일 인증 설정을 확인할 수 없습니다.")
        return redirect(url_for("auth.login", error="service_unavailable"))

    if response is None:
        return redirect(
            url_for("auth.login", error="confirmation_session_missing")
        )
    if not _store_auth_session(response, has_password_auth=True):
        return redirect(url_for("auth.login", error="confirmation_failed"))
    return redirect(url_for("auth.mypage", success="email_confirmed"))


@auth.route("/auth/forgot-password", methods=["GET", "POST"])
def forgot_password():
    if request.method == "GET":
        return render_template("auth/forgot_password.html", alert=_query_alert())

    email = request.form.get("email", "").strip().lower()
    if not email:
        return redirect(url_for("auth.forgot_password", error="email_required"))

    state = secrets.token_urlsafe(32)
    try:
        client = _supabase_client()
        client.auth.reset_password_for_email(
            email,
            options={
                "redirect_to": _auth_url(
                    "auth.reset_password", state=state
                )
            },
        )
        _store_pkce_verifier(client, state)
    except AuthApiError:
        return redirect(url_for("auth.forgot_password", error="email_send_failed"))
    except RuntimeError:
        current_app.logger.exception("Supabase 비밀번호 재설정 설정을 확인할 수 없습니다.")
        return redirect(url_for("auth.forgot_password", error="service_unavailable"))

    return redirect(
        url_for("auth.forgot_password", success="recovery_email_sent")
    )


@auth.route("/auth/reset-password", methods=["GET", "POST"])
def reset_password():
    if request.method == "GET":
        token_hash = request.args.get("token_hash", "").strip()
        code = request.args.get("code", "").strip()
        state = request.args.get("state", "").strip()
        if request.args.get("error"):
            return redirect(
                url_for("auth.forgot_password", error="reset_link_invalid")
            )
        if token_hash or code:
            if token_hash and request.args.get("type") != "recovery":
                return redirect(
                    url_for("auth.forgot_password", error="reset_link_invalid")
                )
            try:
                if token_hash:
                    response = _supabase_client().auth.verify_otp(
                        {"token_hash": token_hash, "type": "recovery"}
                    )
                else:
                    response = _exchange_pkce_code(code, state)
            except AuthApiError:
                return redirect(
                    url_for("auth.forgot_password", error="reset_link_invalid")
                )
            except RuntimeError:
                current_app.logger.exception(
                    "Supabase 비밀번호 재설정 설정을 확인할 수 없습니다."
                )
                return redirect(
                    url_for("auth.forgot_password", error="service_unavailable")
                )

            if response is None:
                return redirect(
                    url_for("auth.forgot_password", error="reset_session_missing")
                )
            if not _store_auth_session(response):
                return redirect(
                    url_for("auth.forgot_password", error="reset_link_invalid")
                )
            return redirect(
                url_for("auth.reset_password", success="recovery_verified")
            )

        if not session.get("user_id") or not session.get("access_token"):
            return redirect(
                url_for("auth.forgot_password", error="reset_link_invalid")
            )
        return render_template("auth/reset_password.html", alert=_query_alert())

    password = request.form.get("password", "")
    password_confirm = request.form.get("password_confirm", "")
    if password != password_confirm:
        return redirect(
            url_for("auth.reset_password", error="password_mismatch")
        )
    if len(password) < 8:
        return redirect(
            url_for("auth.reset_password", error="password_too_short")
        )
    if not session.get("access_token") or not session.get("refresh_token"):
        return redirect(
            url_for("auth.forgot_password", error="reset_link_invalid")
        )

    try:
        client = get_authenticated_supabase_client()
        if client is None:
            return redirect(url_for("auth.login", error="session_expired"))
        try:
            client.auth.set_session(
                session["access_token"],
                session["refresh_token"],
            )
        except AuthError:
            session.clear()
            return redirect(url_for("auth.login", error="session_expired"))
        client.auth.update_user({"password": password})
    except AuthApiError:
        return redirect(
            url_for("auth.forgot_password", error="reset_link_invalid")
        )
    except RuntimeError:
        current_app.logger.exception(
            "Supabase 비밀번호 재설정 설정을 확인할 수 없습니다."
        )
        return redirect(
            url_for("auth.reset_password", error="service_unavailable")
        )

    session.clear()
    return redirect(
        url_for("auth.login", success="password_reset_success")
    )


@auth.route("/mypage")
@login_required
def mypage():
    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    response = (
        client.table("profiles")
        .select("full_name, email, phone")
        .eq("id", session["user_id"])
        .limit(1)
        .execute()
    )
    profiles = response.data or []
    profile = profiles[0] if profiles else {}

    orders_response = (
        client.table("orders")
        .select("id, order_number, status, total_amount, shipping_fee, created_at")
        .eq("profile_id", session["user_id"])
        .order("created_at", desc=True)
        .execute()
    )
    orders = orders_response.data or []
    order_items_by_order = {order["id"]: [] for order in orders}
    if order_items_by_order:
        order_items_response = (
            client.table("order_items")
            .select("order_id, product_name, color, size, quantity, price")
            .in_("order_id", list(order_items_by_order))
            .execute()
        )
        for item in order_items_response.data or []:
            item["price_display"] = "{:,}원".format(item["price"])
            item["subtotal_display"] = "{:,}원".format(
                item["price"] * item["quantity"]
            )
            order_items_by_order.setdefault(item["order_id"], []).append(item)

    for order in orders:
        created_at = order.get("created_at")
        order_status = order.get("status")
        order["created_at_display"] = (
            created_at.replace("T", " ")[:16]
            if isinstance(created_at, str)
            else ""
        )
        order["status_label"], order["status_color"] = ORDER_STATUS_BADGES.get(
            order_status,
            ("상태 확인 중", "secondary"),
        )
        order["items"] = order_items_by_order.get(order["id"], [])
        amounts = order_amounts(order, order["items"])
        if amounts is None:
            current_app.logger.warning("주문 금액 표시 확인 필요: order=%s", order["id"])
        order["total_display"] = (
            "{:,}원".format(amounts[2]) if amounts else "금액 확인 필요"
        )
        order["legacy_amount"] = bool(
            amounts and amounts[2] != won_amount(order["total_amount"])
        )
        order["can_resume_payment"] = bool(
            amounts and amounts[2] > 0 and not order["legacy_amount"]
        )

    refunds_response = (
        client.table("refunds")
        .select(
            "id, order_id, amount, status, created_at, "
            "orders!refunds_order_id_fkey(order_number)"
        )
        .eq("profile_id", session["user_id"])
        .order("created_at", desc=True)
        .execute()
    )
    refunds = []
    for refund in refunds_response.data or []:
        created_at = refund.get("created_at")
        refund_status = refund.get("status")
        related_order = refund.get("orders") or {}
        refund["created_at_display"] = (
            created_at.replace("T", " ")[:16]
            if isinstance(created_at, str)
            else ""
        )
        refund["order_number"] = related_order.get(
            "order_number",
            "주문번호 확인 불가",
        )
        refund["amount_display"] = "{:,}원".format(refund.get("amount") or 0)
        refund["status_label"], refund["status_badge_class"] = (
            REFUND_STATUS_BADGES.get(
                refund_status,
                ("상태 확인 중", "text-bg-secondary"),
            )
        )
        refunds.append(refund)

    return render_template(
        "auth/mypage.html",
        profile=profile,
        orders=orders,
        refunds=refunds,
        refund_categories=REFUND_CATEGORIES,
        alert=_query_alert(),
        has_password_auth=session.get("has_password_auth", False),
    )


@auth.route("/order/<order_id>/refund", methods=["POST"])
@login_required
def request_refund(order_id):
    client = get_authenticated_supabase_client()
    if client is None:
        return redirect(url_for("auth.login", error="session_expired"))

    profile_id = session["user_id"]
    try:
        order_response = (
            client.table("orders")
            .select("id, status")
            .eq("id", order_id)
            .eq("profile_id", profile_id)
            .limit(1)
            .execute()
        )
    except (APIError, httpx.HTTPError):
        current_app.logger.exception("환불 신청 주문 조회 실패")
        return redirect(url_for("auth.mypage", error="refund_request_failed"))
    if not order_response.data:
        return redirect(url_for("auth.mypage", error="refund_order_not_found"))

    order = order_response.data[0]

    def find_requested_refund():
        return (
            client.table("refunds")
            .select("id, category, reason, amount, status")
            .eq("profile_id", profile_id)
            .eq("order_id", order_id)
            .eq("status", "requested")
            .order("created_at", desc=True)
            .limit(1)
            .execute()
            .data
            or []
        )

    try:
        existing_refunds = find_requested_refund()
    except (APIError, httpx.HTTPError):
        current_app.logger.exception("기존 환불 신청 조회 실패")
        return redirect(url_for("auth.mypage", error="refund_request_failed"))

    if order["status"] == "refund_requested" and existing_refunds:
        return redirect(url_for("auth.mypage", success="refund_already_requested"))
    if order["status"] != "delivered":
        return redirect(url_for("auth.mypage", error="refund_not_available"))

    if existing_refunds:
        refund = existing_refunds[0]
    else:
        category = request.form.get("category", "").strip()
        reason = request.form.get("reason", "").strip()
        if category not in REFUND_CATEGORIES or not reason or len(reason) > 1000:
            return redirect(url_for("auth.mypage", error="refund_reason_required"))

        try:
            insert_response = (
                client.table("refunds")
                .insert(
                    {
                        "profile_id": profile_id,
                        "order_id": order_id,
                        "category": category,
                        "reason": reason,
                    }
                )
                .select("id, category, reason, amount, status")
                .execute()
            )
        except (APIError, httpx.HTTPError):
            current_app.logger.exception("환불 신청 INSERT 실패")
            try:
                existing_refunds = find_requested_refund()
            except (APIError, httpx.HTTPError):
                current_app.logger.exception("환불 신청 재조회 실패")
                return redirect(
                    url_for("auth.mypage", error="refund_request_failed")
                )
            if not existing_refunds:
                return redirect(
                    url_for("auth.mypage", error="refund_request_failed")
                )
            refund = existing_refunds[0]
        else:
            if not insert_response.data or not insert_response.data[0].get("id"):
                current_app.logger.error("환불 신청 INSERT 응답에 ID가 없습니다.")
                return redirect(
                    url_for("auth.mypage", error="refund_request_failed")
                )
            refund = insert_response.data[0]

    try:
        trusted_client = get_trusted_supabase_client()
        process_response = trusted_client.rpc(
            "process_refund_request",
            {
                "p_order_id": order_id,
                "p_profile_id": profile_id,
                "p_refund_id": refund["id"],
            },
        ).execute()
    except (APIError, httpx.HTTPError, RuntimeError):
        current_app.logger.exception("환불 신청 트랜잭션 실패")
        return redirect(
            url_for("auth.mypage", error="refund_processing_failed")
        )

    if (
        len(process_response.data or []) != 1
        or process_response.data[0].get("refund_id") != refund["id"]
    ):
        current_app.logger.error("환불 신청 RPC 결과를 확인할 수 없습니다.")
        return redirect(
            url_for("auth.mypage", error="refund_processing_failed")
        )

    return redirect(url_for("auth.mypage", success="refund_request_success"))


@auth.route("/mypage/change-password", methods=["POST"])
@login_required
def change_password():
    if not session.get("has_password_auth"):
        return redirect(
            url_for("auth.mypage", error="password_change_unavailable")
        )

    current_password = request.form.get("current_password", "")
    new_password = request.form.get("new_password", "")
    password_confirm = request.form.get("password_confirm", "")
    if not current_password or not new_password or not password_confirm:
        return redirect(url_for("auth.mypage", error="password_fields_required"))
    if new_password != password_confirm:
        return redirect(url_for("auth.mypage", error="password_mismatch"))
    if len(new_password) < 8:
        return redirect(url_for("auth.mypage", error="password_too_short"))

    try:
        _supabase_client().auth.sign_in_with_password(
            {
                "email": session.get("user_email", ""),
                "password": current_password,
            }
        )
    except AuthApiError as error:
        if _auth_error_code(error) == "invalid_credentials":
            return redirect(
                url_for("auth.mypage", error="current_password_incorrect")
            )
        return redirect(url_for("auth.mypage", error="password_change_failed"))
    except RuntimeError:
        current_app.logger.exception("Supabase 비밀번호 검증 설정을 확인할 수 없습니다.")
        return redirect(url_for("auth.mypage", error="service_unavailable"))

    if new_password == current_password:
        return redirect(url_for("auth.mypage", error="password_unchanged"))

    try:
        client = get_authenticated_supabase_client()
        if client is None:
            return redirect(url_for("auth.login", error="session_expired"))
        try:
            client.auth.set_session(
                session["access_token"],
                session["refresh_token"],
            )
        except AuthError:
            session.clear()
            return redirect(url_for("auth.login", error="session_expired"))
        client.auth.update_user({"password": new_password})
    except AuthApiError:
        return redirect(url_for("auth.mypage", error="password_change_failed"))
    except RuntimeError:
        current_app.logger.exception("Supabase 비밀번호 변경 설정을 확인할 수 없습니다.")
        return redirect(url_for("auth.mypage", error="service_unavailable"))

    return redirect(
        url_for("auth.mypage", success="password_change_success")
    )


@auth.route("/auth/microsoft")
def microsoft_login():
    try:
        client = _supabase_client()
        response = client.auth.sign_in_with_oauth(
            {
                "provider": "azure",
                "options": {
                    "redirect_to": _auth_url("auth.callback"),
                    "scopes": "email",
                },
            }
        )
        _store_pkce_verifier(client)
    except RuntimeError:
        current_app.logger.exception("Supabase Microsoft 로그인 설정을 확인할 수 없습니다.")
        return redirect(url_for("auth.login", error="service_unavailable"))

    return redirect(response.url)


@auth.route("/auth/kakao")
def kakao_login():
    try:
        client = _supabase_client()
        response = client.auth.sign_in_with_oauth(
            {
                "provider": "kakao",
                "options": {
                    "redirect_to": _auth_url("auth.callback"),
                },
            }
        )
        _store_pkce_verifier(client)
    except RuntimeError:
        current_app.logger.exception("Supabase 카카오 로그인 설정을 확인할 수 없습니다.")
        return redirect(url_for("auth.login", error="service_unavailable"))

    return redirect(response.url)


@auth.route("/auth/callback")
def callback():
    code = request.args.get("code", "").strip()
    state = request.args.get("state", "").strip()
    provider_error = request.args.get("error_description", "").casefold()
    if "error getting user email from external provider" in provider_error:
        return redirect(url_for("auth.login", error="provider_email_missing"))
    if not code or request.args.get("error"):
        return redirect(url_for("auth.login", error="callback_failed"))

    try:
        response = _exchange_pkce_code(code, state)
    except (AuthApiError, RuntimeError):
        current_app.logger.exception("Supabase 소셜 로그인 콜백을 처리하지 못했습니다.")
        return redirect(url_for("auth.login", error="callback_failed"))

    if response is None or not _store_auth_session(response):
        return redirect(url_for("auth.login", error="callback_failed"))
    return redirect(url_for("auth.mypage"))


@auth.route("/auth/logout", methods=["GET"])
def logout():
    access_token = session.get("access_token")
    refresh_token = session.get("refresh_token")
    revocation_failed = False

    try:
        if access_token and refresh_token:
            client = _supabase_client(access_token)
            client.auth.set_session(access_token, refresh_token)
            client.auth.sign_out({"scope": "local"})
    except AuthError as error:
        current_app.logger.warning(
            "Supabase 로그아웃 세션 폐기 실패 (code=%s, status=%s)",
            _auth_error_code(error) or "unknown",
            getattr(error, "status", "unknown"),
        )
        revocation_failed = True
    finally:
        session.clear()

    if revocation_failed:
        return redirect(url_for("auth.login", error="logout_revocation_failed"))
    return redirect(url_for("auth.login", success="logout_success"))

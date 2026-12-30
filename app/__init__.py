import os
import tempfile

from cachelib.file import FileSystemCache
from flask import Flask, render_template
from dotenv import load_dotenv
from flask_session import Session


def _writable_session_dir(candidates: list[str | None], app: Flask) -> str:
    checked = set()
    for candidate in candidates:
        if not candidate:
            continue
        path = os.path.abspath(os.path.expanduser(candidate))
        normalized_path = os.path.normcase(path)
        if normalized_path in checked:
            continue
        checked.add(normalized_path)

        try:
            os.makedirs(path, mode=0o700, exist_ok=True)
            if os.name != "nt":
                os.chmod(path, 0o700)
            with tempfile.NamedTemporaryFile(dir=path, prefix=".write-check-"):
                pass
            return path
        except OSError as error:
            app.logger.warning(
                "세션 저장 경로를 사용할 수 없습니다. 경로를 건너뜁니다: %s (%s)",
                path,
                error,
            )

    raise RuntimeError("세션 파일을 저장할 수 있는 쓰기 가능한 경로가 없습니다.")


def create_app():
    """Flask 애플리케이션을 만들고 필요한 설정과 라우트를 연결합니다."""
    load_dotenv()
    app = Flask(__name__)
    secret_key = os.getenv("FLASK_SECRET_KEY")
    if not secret_key:
        raise RuntimeError("FLASK_SECRET_KEY 환경 변수가 설정되지 않았습니다.")
    app.secret_key = secret_key

    azure_home = os.getenv("HOME")
    session_file_dir = _writable_session_dir(
        [
            os.getenv("SESSION_FILE_DIR"),
            os.path.join(azure_home, ".vibe-fashion", "sessions")
            if azure_home
            else None,
            os.path.join(os.path.expanduser("~"), ".vibe-fashion", "sessions"),
            os.path.join(tempfile.gettempdir(), "vibe-fashion", "sessions"),
        ],
        app,
    )

    auth_pkce_cache_dir = os.path.join(session_file_dir, "auth-pkce")
    os.makedirs(auth_pkce_cache_dir, mode=0o700, exist_ok=True)
    if os.name != "nt":
        os.chmod(auth_pkce_cache_dir, 0o700)

    app.config.update(
        SESSION_TYPE="filesystem",
        SESSION_FILE_DIR=session_file_dir,
        SESSION_FILE_MODE=0o600,
        SESSION_PERMANENT=False,
        SESSION_USE_SIGNER=True,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_SECURE=os.getenv(
            "SITE_URL", "http://localhost:5000"
        ).startswith("https://"),
    )
    app.extensions["auth_pkce_cache"] = FileSystemCache(
        auth_pkce_cache_dir,
        default_timeout=3600,
        mode=0o600,
    )
    Session(app)

    from app.routes import auth, main

    app.register_blueprint(main)
    app.register_blueprint(auth)

    @app.errorhandler(403)
    def handle_forbidden(_error):
        return (
            render_template(
                "product_error.html",
                message="이 페이지에 접근할 권한이 없습니다.",
                error_title="접근 권한이 없습니다",
                error_hint="계정 권한을 확인하거나 쇼핑을 계속해 주세요.",
            ),
            403,
        )

    return app

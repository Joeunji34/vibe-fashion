import os

from flask import Flask
from dotenv import load_dotenv


def create_app():
    """Flask 애플리케이션을 만들고 필요한 설정과 라우트를 연결합니다."""
    load_dotenv()
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-key-change-me")

    from app.routes import main

    app.register_blueprint(main)
    return app

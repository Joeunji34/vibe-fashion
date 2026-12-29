import os

from supabase import create_client


def get_trusted_supabase_client():
    supabase_url = os.getenv("SUPABASE_URL")
    supabase_secret_key = os.getenv("SUPABASE_SECRET_KEY")
    if not supabase_url or not supabase_secret_key:
        raise RuntimeError("Supabase 신뢰된 서버 환경 변수가 설정되지 않았습니다.")
    return create_client(supabase_url, supabase_secret_key)

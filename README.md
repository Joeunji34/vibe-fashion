# Vibe-Fashion 쇼핑몰 구축 프로젝트
- 이 프로젝트는 바이브코딩 실습용으로 만들어졌습니다.

## 이메일 인증 설정
- `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `FLASK_SECRET_KEY`, `SITE_URL`을 환경 변수로 설정합니다.
- Supabase의 허용 리디렉션 URL에 `{SITE_URL}/auth/confirm?state=*`와 `{SITE_URL}/auth/reset-password?state=*`를 등록해야 합니다.
- 기본 `SITE_URL`은 `http://localhost:5000`입니다. Supabase의 Site URL 및 허용 리디렉션 URL에 이 주소를 등록하세요.
- 프로젝트 팀 외 이메일 주소로 인증 메일을 보내려면 Supabase Auth의 SMTP 설정에 Custom SMTP를 구성해야 합니다. Supabase 기본 발송은 테스트용으로 제한됩니다.
- `SESSION_FILE_DIR`은 Flask 세션과 1시간 유효한 PKCE 검증기 파일을 함께 저장하므로 소스 저장소 외부의 지속 가능한 경로로 설정합니다. Azure App Service에서는 운영체제에 맞는 영구 경로를 사용하고, 여러 인스턴스로 확장하기 전에는 공유 세션 저장소로 전환해야 합니다.
- Unix 계열에서는 세션 디렉터리와 파일 권한을 각각 `0700`, `0600`으로 제한합니다. Windows에서는 `SESSION_FILE_DIR`에 해당하는 디렉터리 ACL을 앱 실행 계정만 접근하도록 설정합니다. 브라우저 쿠키에는 세션 ID만 저장되며 Supabase 토큰은 저장되지 않습니다.

### Supabase 확인 이메일 템플릿
Supabase Dashboard의 **Authentication → Email Templates → Confirm signup**에서 HTML 본문에 실제 링크를 포함해야 합니다. Markdown 문구만 넣으면 메일에 클릭 가능한 인증 링크가 생성되지 않습니다.

```html
<h2>이메일 주소 확인</h2>
<p>가입을 완료하려면 아래 링크를 클릭해 주세요.</p>
<p>
  <a href="{{ .SiteURL }}/auth/confirm?token_hash={{ .TokenHash }}&amp;type=email">
    Confirm email address
  </a>
</p>
```

Supabase의 **Site URL**을 앱의 `SITE_URL`과 동일하게 설정합니다. 이 링크는 서버에서 `verify_otp`로 검증되므로 가입 시 사용한 브라우저의 PKCE 세션에 의존하지 않습니다. 기본 Supabase `ConfirmationURL`을 사용하는 경우에도 `state`가 허용 리디렉션 URL에 포함되어야 합니다.

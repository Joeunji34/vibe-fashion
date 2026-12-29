# Vibe-Fashion 쇼핑몰 구축 프로젝트
- 이 프로젝트는 바이브코딩 실습용으로 만들어졌습니다.

## 이메일 인증 설정
- `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `FLASK_SECRET_KEY`, `SITE_URL`을 환경 변수로 설정합니다.
- Supabase의 허용 리디렉션 URL에 `{SITE_URL}/auth/confirm?state=*`, `{SITE_URL}/auth/reset-password?state=*`, `{SITE_URL}/auth/callback`을 등록해야 합니다.
- Microsoft 소셜 로그인을 사용하려면 Supabase Auth의 Azure 공급자를 활성화합니다. Microsoft Entra 앱에는 Supabase 대시보드에 표시되는 공급자 콜백 URL(일반적으로 `https://<project-ref>.supabase.co/auth/v1/callback`)을 등록하고, 앱 콜백 `{SITE_URL}/auth/callback`은 Supabase 허용 리디렉션 URL에 추가합니다.
- Entra 앱이 단일 테넌트(이 조직 디렉터리의 계정만)라면 Supabase Auth의 Azure 공급자 설정에서 **Azure Tenant URL**을 `https://login.microsoftonline.com/<tenant-id>`로 지정합니다. 멀티테넌트 앱은 기본 `common`, 개인 Microsoft 계정 전용 앱은 `https://login.microsoftonline.com/consumers`를 사용합니다.
- Supabase Azure 공급자는 유효한 이메일 주소가 필요하며 앱은 `email` scope를 이미 요청합니다. Microsoft Entra 앱 등록의 **Token configuration**에서 **Add optional claim > ID > email**을 추가해 ID 토큰에 이메일 claim을 포함합니다. 이메일이 없는 계정은 이 방식으로 로그인할 수 없습니다. 이메일 검증 여부까지 확인하려면 Supabase가 권장하는 `xms_edov` ID 토큰 claim도 추가합니다.
- 기본 `SITE_URL`은 `http://localhost:5000`입니다. Supabase의 Site URL 및 허용 리디렉션 URL에 이 주소를 등록하세요.
- 프로젝트 팀 외 이메일 주소로 인증 메일을 보내려면 Supabase Auth의 SMTP 설정에 Custom SMTP를 구성해야 합니다. Supabase 기본 발송은 테스트용으로 제한됩니다.
- `SESSION_FILE_DIR`은 Flask 세션과 1시간 유효한 PKCE 검증기 파일을 함께 저장하므로 소스 저장소 외부의 지속 가능한 경로로 설정합니다. Azure App Service에서는 운영체제에 맞는 영구 경로를 사용하고, 여러 인스턴스로 확장하기 전에는 공유 세션 저장소로 전환해야 합니다.
- Unix 계열에서는 세션 디렉터리와 파일 권한을 각각 `0700`, `0600`으로 제한합니다. Windows에서는 `SESSION_FILE_DIR`에 해당하는 디렉터리 ACL을 앱 실행 계정만 접근하도록 설정합니다. 브라우저 쿠키에는 세션 ID만 저장되며 Supabase 토큰은 저장되지 않습니다.
- `/products/<product_id>`는 상품 상세와 재고 옵션을 공개 조회합니다. 색상을 선택하면 `/products/<product_id>/options?color=...`에서 해당 색상의 사이즈별 재고를 가져오며, `/products/<product_id>/cart`와 JSON API `POST /cart/add`는 로그인 사용자의 장바구니에 상품 옵션을 추가합니다. `/cart/add` 요청에는 `option_id`, `quantity`를 전달하며, JWT로 옵션 상품과 재고를 확인하고 기존 수량에 누적한 뒤 옵션별로 upsert합니다. `GET /cart`는 상품·옵션 정보와 재고를 표시하고, 50,000원 미만일 때 3,000원 배송비를 계산합니다. 품절 항목은 주문을 막고 품절 안내를 표시합니다. `PATCH /cart/<cart_id>`는 본인 장바구니 항목의 옵션·수량과 재고를 확인해 갱신하고 새 소계를 반환합니다. 장바구니의 색상·사이즈·수량 선택란이나 +/- 버튼으로 값을 변경하면 새로고침 없이 항목 소계와 합계가 갱신되며, 이미 존재하는 대상 옵션은 입력한 수량으로 대체하고 기존 항목을 제거합니다. `DELETE /cart/<cart_id>`는 본인 항목만 삭제하며 Bootstrap 확인 모달에서 확인한 뒤 새로고침 없이 목록과 합계를 갱신합니다. `GET /order/checkout`은 품절이 없는 장바구니의 읽기 전용 주문 목록과 배송지 폼을 표시합니다. `POST /order/create`는 사용자 JWT로 주문과 가격 스냅샷을 만든 뒤 주문 소유권·현재 가격·재고를 다시 검증하고, 조건부 재고 차감·주문 금액 저장·장바구니 삭제·paid 상태 저장을 순서대로 진행합니다. 이 단계들은 하나의 트랜잭션이 아니므로 중간 오류 시 앞선 변경이 자동으로 롤백되지 않으며 완료 페이지로 이동하지 않습니다. 테스트 또는 디버그 모드에서만 더미 결제를 허용하고 실제 결제는 진행하지 않습니다. 모든 단계가 성공하면 `/order/complete/<order_id>`에서 본인 paid 주문을 확인할 수 있습니다. 주문 최종화에 `SUPABASE_SECRET_KEY`가 필요하며 서버 환경에서만 설정해야 합니다. 이 키는 클라이언트로 전달하거나 사용자 JWT 대신 사용하는 용도가 아닙니다.
- `profiles`, `carts`, `orders`, `refunds`를 조회·수정하는 사용자 보호 라우트는 `app.routes.auth.get_authenticated_supabase_client()`가 반환하는 요청별 클라이언트를 사용합니다. 이 클라이언트는 `SUPABASE_PUBLISHABLE_KEY`와 해당 세션의 `Authorization: Bearer <JWT>`를 사용하며, 서버 측 refresh token으로 만료된 access token을 갱신합니다. 각 테이블에는 `auth.uid()` 기준의 RLS 정책을 적용하고 사용자 요청에서 전역 클라이언트나 `SUPABASE_SECRET_KEY`로 대체하지 않습니다. carts의 조회·추가·수정·삭제와 orders 생성 라우트는 있으나, `profiles`, `orders`, `refunds`의 나머지 CRUD 및 RLS 정책 정의는 저장소에 없습니다.

- 마이페이지는 사용자 JWT와 `profile_id` 필터로 최신 주문을 조회해 주문번호·일시·총 금액·상태 배지를 표시하고, 아코디언에서 주문 상품을 확인할 수 있습니다. delivered 주문에는 환불 신청 버튼을 표시합니다.
- 마이페이지 환불 내역은 사용자 JWT로 `profile_id`가 일치하는 `refunds` 행을 최신순 조회하고, 연결된 주문번호·신청일·금액·처리 상태를 표시합니다.
- `POST /order/<order_id>/refund`는 사용자 JWT로 본인 배송 완료 주문에 환불 신청을 저장하고, 서버 RPC 트랜잭션에서 환불 금액과 주문 상태를 함께 갱신합니다. 동시 중복 신청은 DB의 부분 유니크 인덱스로 막으며, RPC 실패 시 기존 requested 신청을 재시도합니다.
- 더미 결제는 기본적으로 테스트·디버그 모드에서만 허용합니다. 테스트 전용 Azure App Service에서만 앱 설정 `DUMMY_PAYMENT_ENABLED=true`로 명시적으로 활성화할 수 있으며, 이 설정은 주문을 paid로 기록하고 재고를 차감하므로 운영 DB에서는 설정하지 마세요.
- 체크아웃 배송지 입력은 Kakao 우편번호(Postcode) 검색으로 우편번호와 기본 주소를 선택하며, 선택한 주소와 상세 주소를 `shipping_address`로 저장합니다. 주소 검색 스크립트는 `t1.kakaocdn.net`에서 로드합니다.
- 주문 완료 페이지는 로그인한 사용자의 주문만 조회하며 주문 상태별 배지와 결제 완료 안내, 주문번호, 배송지, 상품 목록, 상품 금액과 배송비를 표시합니다. 페이지에서 마이페이지 또는 쇼핑 계속하기로 이동할 수 있습니다.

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

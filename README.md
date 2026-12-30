# Vibe-Fashion 쇼핑몰 구축 프로젝트
- 이 프로젝트는 바이브코딩 실습용으로 만들어졌습니다.

## 토스페이먼츠 결제 설정
- 서버 환경 변수에 토스 API 개별 테스트 키 `TOSSPAYMENTS_CLIENT_KEY`와 `TOSSPAYMENTS_SECRET_KEY`를 설정합니다. 기존 `TOSS_CLIENT_KEY`와 `TOSS_SECRET_KEY`도 함께 사용할 수 있지만 두 이름의 키를 섞지 않으며, `TOSSPAYMENTS_` 설정이 우선합니다. 동일한 테스트 키 쌍(`test_ck_...` / `test_sk_...`)만 지원하며 라이브 키는 사용할 수 없습니다. 클라이언트 키는 결제 페이지에서 사용하고 시크릿 키는 서버에서만 사용합니다.
- 로컬 접속에서는 `SITE_URL`이 없으면 현재 접속한 루프백 주소를 결제 복귀 주소로 사용합니다. 그 외 환경에서는 `SITE_URL`을 HTTPS 기본 주소로 설정하고, Supabase 주문 최종화를 위해 서버 전용 `SUPABASE_SECRET_KEY`도 설정합니다. 토스 시크릿 키와 Supabase secret key는 브라우저나 로그에 노출하지 마세요.
- 기존 테이블을 사용하는 테스트 전용 처리이므로 DB 마이그레이션은 필요하지 않습니다. 토스 테스트 결제는 실제 금액을 청구하지 않지만 연결된 DB의 주문과 재고를 변경하므로 테스트 DB에서만 사용하세요.
- 토스 승인과 DB 트랜잭션은 원자적으로 묶이지 않습니다. 승인 결과가 불명확하거나 승인 후 RPC가 실패하면 다시 결제하지 말고 관리자가 토스 결제 상태와 DB를 확인해야 합니다. 승인 요청의 주문별 멱등키는 토스 정책상 15일간 유효합니다. 테스트되지 않은 라이브 결제에는 사용할 수 없습니다.
- 현재 주문서는 토스페이먼츠 결제창 SDK v2의 카드 결제(`CARD`)를 사용하며 더미 결제는 지원하지 않습니다. 신규 `orders.total_amount`에는 배송비를 포함한 최종 금액을 저장합니다. 기존 주문의 금액 표시는 주문 상품 내역을 기준으로 호환하며, 이전 방식의 미결제 주문은 새로 주문해야 합니다. 무료 주문은 지원하지 않습니다.
- `/payment/fail`은 전달받은 실패 사유를 안내합니다. `/payment/cancel/<order_id>`는 CSRF 검증을 거친 본인 `paid` 주문의 전체 취소만 처리하며, 토스의 전체 취소를 확인한 후 `cancel_payment` RPC를 호출합니다. 관리자 대리 취소와 부분 취소는 지원하지 않습니다. 취소 결과나 RPC 결과를 확인하지 못한 경우 관리자에게 토스·DB 상태 확인과 복구를 요청해야 합니다.

## 이메일 인증 설정
- `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`, `FLASK_SECRET_KEY`, `SITE_URL`을 환경 변수로 설정합니다.
- Supabase의 허용 리디렉션 URL에 `{SITE_URL}/auth/confirm?state=*`, `{SITE_URL}/auth/reset-password?state=*`, `{SITE_URL}/auth/callback`을 등록해야 합니다.
- Microsoft 소셜 로그인을 사용하려면 Supabase Auth의 Azure 공급자를 활성화합니다. Microsoft Entra 앱에는 Supabase 대시보드에 표시되는 공급자 콜백 URL(일반적으로 `https://<project-ref>.supabase.co/auth/v1/callback`)을 등록하고, 앱 콜백 `{SITE_URL}/auth/callback`은 Supabase 허용 리디렉션 URL에 추가합니다.
- Entra 앱이 단일 테넌트(이 조직 디렉터리의 계정만)라면 Supabase Auth의 Azure 공급자 설정에서 **Azure Tenant URL**을 `https://login.microsoftonline.com/<tenant-id>`로 지정합니다. 멀티테넌트 앱은 기본 `common`, 개인 Microsoft 계정 전용 앱은 `https://login.microsoftonline.com/consumers`를 사용합니다.
- Supabase Azure 공급자는 유효한 이메일 주소가 필요하며 앱은 `email` scope를 이미 요청합니다. Microsoft Entra 앱 등록의 **Token configuration**에서 **Add optional claim > ID > email**을 추가해 ID 토큰에 이메일 claim을 포함합니다. 이메일이 없는 계정은 이 방식으로 로그인할 수 없습니다. 이메일 검증 여부까지 확인하려면 Supabase가 권장하는 `xms_edov` ID 토큰 claim도 추가합니다.
- 기본 `SITE_URL`은 `http://localhost:5000`입니다. Supabase의 Site URL 및 허용 리디렉션 URL에 이 주소를 등록하세요.
- `GET /admin/products`는 관리자만 접근할 수 있으며, 전체 상품과 상품 옵션별 재고 합계를 이름·카테고리·가격·재고·활성 상태 목록으로 표시합니다. 상품 등록·수정·비활성화 기능은 포함하지 않습니다.
- 프로젝트 팀 외 이메일 주소로 인증 메일을 보내려면 Supabase Auth의 SMTP 설정에 Custom SMTP를 구성해야 합니다. Supabase 기본 발송은 테스트용으로 제한됩니다.
- `SESSION_FILE_DIR`은 Flask 세션과 1시간 유효한 PKCE 검증기 파일을 함께 저장하므로 소스 저장소 외부의 지속 가능한 경로로 설정합니다. Azure App Service에서는 운영체제에 맞는 영구 경로를 사용하고, 여러 인스턴스로 확장하기 전에는 공유 세션 저장소로 전환해야 합니다.
- Unix 계열에서는 세션 디렉터리와 파일 권한을 각각 `0700`, `0600`으로 제한합니다. Windows에서는 `SESSION_FILE_DIR`에 해당하는 디렉터리 ACL을 앱 실행 계정만 접근하도록 설정합니다. 브라우저 쿠키에는 세션 ID만 저장되며 Supabase 토큰은 저장되지 않습니다.
- `/products/<product_id>`는 상품 상세와 재고 옵션을 공개 조회합니다. 색상을 선택하면 `/products/<product_id>/options?color=...`에서 해당 색상의 사이즈별 재고를 가져오며, `/products/<product_id>/cart`와 JSON API `POST /cart/add`는 로그인 사용자의 장바구니에 상품 옵션을 추가합니다. `/cart/add` 요청에는 `option_id`, `quantity`를 전달합니다. 두 경로 모두 사용자 JWT로 기존 수량과 재고를 확인하고 같은 옵션의 수량을 누적하며, 동시에 변경된 경우 다시 확인합니다. `GET /cart`는 상품·옵션 정보와 재고를 표시하고, 50,000원 미만일 때 3,000원 배송비를 계산합니다. 품절 항목은 주문을 막고 품절 안내를 표시합니다. `PATCH /cart/<cart_id>`는 본인 장바구니 항목의 옵션·수량과 재고를 확인해 갱신하고 새 소계를 반환합니다. 장바구니의 색상·사이즈·수량 선택란이나 +/- 버튼으로 값을 변경하면 새로고침 없이 항목 소계와 합계가 갱신되며, 이미 존재하는 대상 옵션은 입력한 수량으로 대체하고 기존 항목을 제거합니다. `DELETE /cart/<cart_id>`는 본인 항목만 삭제하며 Bootstrap 확인 모달에서 확인한 뒤 새로고침 없이 목록과 합계를 갱신합니다. `GET /order/checkout`은 품절이 없는 장바구니의 읽기 전용 주문 목록과 배송지 폼을 표시합니다. `POST /order/create`는 사용자 JWT로 주문과 상품 가격 스냅샷을 만들고 주문 소유권·현재 가격·재고를 다시 검증합니다. 금액을 저장한 뒤 주문을 `pending` 상태로 유지하고 `/payment/checkout/<order_id>`로 이동합니다. 승인 요청에는 주문별 멱등키를 사용하며 승인 확인 후 `complete_payment` RPC가 재고 차감·장바구니 정리·`paid` 전환을 처리합니다. 장바구니 항목의 옵션·수량이 주문과 일치할 때만 삭제하며 같은 수량으로 변경된 항목은 구분할 수 없습니다. 승인 결과가 불명확하거나 RPC가 실패하면 관리자가 토스와 DB 상태를 확인해야 합니다. 결제 완료 후 `/order/complete/<order_id>`에서 본인 주문을 확인할 수 있습니다. 주문 최종화에 `SUPABASE_SECRET_KEY`가 필요하며 서버 환경에서만 설정해야 합니다. 이 키는 클라이언트로 전달하거나 사용자 JWT 대신 사용하는 용도가 아닙니다.
- 마이페이지의 결제대기 주문에서 결제를 계속할 수 있습니다. 결제창을 열기 전 토스의 주문번호별 승인 내역과 현재 상품 가격·재고를 다시 확인하며, 기존 결제가 있거나 조회 결과가 불명확하면 재결제 대신 관리자 확인을 안내합니다. 조회는 동시 진행 중인 결제를 잠그지 않으므로 여러 창에서 동시에 결제하지 않아야 합니다. 결제창 표시 이후에도 재고는 변할 수 있고 승인 후 주문 처리가 실패하면 관리자가 복구해야 합니다.
- `profiles`, `carts`, `orders`, `refunds`를 조회·수정하는 사용자 보호 라우트는 `app.routes.auth.get_authenticated_supabase_client()`가 반환하는 요청별 클라이언트를 사용합니다. 이 클라이언트는 `SUPABASE_PUBLISHABLE_KEY`와 해당 세션의 `Authorization: Bearer <JWT>`를 사용하며, 서버 측 refresh token으로 만료된 access token을 갱신합니다. 각 테이블에는 `auth.uid()` 기준의 RLS 정책을 적용하고 사용자 요청에서 전역 클라이언트나 `SUPABASE_SECRET_KEY`로 대체하지 않습니다. carts의 조회·추가·수정·삭제와 orders 생성 라우트는 있으나, `profiles`, `orders`, `refunds`의 나머지 CRUD 및 RLS 정책 정의는 저장소에 없습니다.

- 마이페이지는 사용자 JWT와 `profile_id` 필터로 최신 주문을 조회해 주문번호·일시·총 금액·상태 배지를 표시하고, 아코디언에서 주문 상품을 확인할 수 있습니다. delivered 주문에는 환불 신청 버튼을 표시합니다.
- 마이페이지 환불 내역은 사용자 JWT로 `profile_id`가 일치하는 `refunds` 행을 최신순 조회하고, 연결된 주문번호·신청일·금액·처리 상태를 표시합니다.
- `POST /order/<order_id>/refund`는 사용자 JWT로 본인 배송 완료 주문에 환불 신청을 저장하고, 서버 RPC 트랜잭션에서 환불 금액과 주문 상태를 함께 갱신합니다. 동시 중복 신청은 DB의 부분 유니크 인덱스로 막으며, RPC 실패 시 기존 requested 신청을 재시도합니다.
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

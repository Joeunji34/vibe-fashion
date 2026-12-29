-- 환불 신청 단일 트랜잭션 처리와 주문별 대기 신청 중복 방지를 구성합니다.
CREATE UNIQUE INDEX IF NOT EXISTS refunds_one_requested_per_order_idx
ON public.refunds (order_id)
WHERE status = 'requested';

CREATE OR REPLACE FUNCTION public.process_refund_request(
    p_order_id uuid,
    p_profile_id uuid,
    p_refund_id uuid
)
RETURNS TABLE(refund_id uuid, amount numeric)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $function$
DECLARE
    v_order public.orders%ROWTYPE;
    v_refund public.refunds%ROWTYPE;
    v_product_amount numeric;
    v_refund_amount numeric;
BEGIN
    SELECT o.*
    INTO v_order
    FROM public.orders AS o
    WHERE o.id = p_order_id
      AND o.profile_id = p_profile_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION '주문을 찾을 수 없거나 소유자가 일치하지 않습니다.'
            USING ERRCODE = 'P0002';
    END IF;

    IF v_order.status <> 'delivered' THEN
        RAISE EXCEPTION '배송 완료된 주문만 환불 신청할 수 있습니다.'
            USING ERRCODE = 'P0001';
    END IF;

    SELECT r.*
    INTO v_refund
    FROM public.refunds AS r
    WHERE r.id = p_refund_id
      AND r.order_id = p_order_id
      AND r.profile_id = p_profile_id
      AND r.status = 'requested'
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION '환불 신청을 찾을 수 없거나 상태가 올바르지 않습니다.'
            USING ERRCODE = 'P0002';
    END IF;

    IF v_refund.category NOT IN (
        '단순변심',
        '상품불량',
        '배송오류',
        '사이즈불일치',
        '기타'
    ) OR pg_catalog.btrim(v_refund.reason) = '' THEN
        RAISE EXCEPTION '환불 사유가 올바르지 않습니다.'
            USING ERRCODE = 'P0001';
    END IF;

    SELECT COALESCE(pg_catalog.sum(oi.price * oi.quantity), 0)
    INTO v_product_amount
    FROM public.order_items AS oi
    WHERE oi.order_id = p_order_id;

    v_refund_amount := v_product_amount;
    IF v_refund.category IN ('상품불량', '배송오류') THEN
        v_refund_amount := v_refund_amount + v_order.shipping_fee;
    END IF;

    UPDATE public.refunds
    SET amount = v_refund_amount,
        updated_at = pg_catalog.now()
    WHERE id = p_refund_id
      AND profile_id = p_profile_id
      AND status = 'requested';

    IF NOT FOUND THEN
        RAISE EXCEPTION '환불 금액을 저장하지 못했습니다.'
            USING ERRCODE = 'P0001';
    END IF;

    UPDATE public.orders
    SET status = 'refund_requested',
        updated_at = pg_catalog.now()
    WHERE id = p_order_id
      AND profile_id = p_profile_id
      AND status = 'delivered';

    IF NOT FOUND THEN
        RAISE EXCEPTION '주문 상태를 갱신하지 못했습니다.'
            USING ERRCODE = 'P0001';
    END IF;

    RETURN QUERY
    SELECT v_refund.id, v_refund_amount;
END;
$function$;

REVOKE ALL ON FUNCTION public.process_refund_request(uuid, uuid, uuid)
FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.process_refund_request(uuid, uuid, uuid)
TO service_role;

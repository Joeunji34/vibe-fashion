CREATE OR REPLACE FUNCTION public.approve_refund(p_refund_id uuid)
RETURNS text
LANGUAGE plpgsql
SET search_path = ''
AS $function$
DECLARE
    v_refund public.refunds%ROWTYPE;
BEGIN
    SELECT r.*
    INTO v_refund
    FROM public.refunds AS r
    WHERE r.id = p_refund_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RETURN 'not_found';
    END IF;

    IF v_refund.status <> 'requested' THEN
        RETURN 'conflict';
    END IF;

    UPDATE public.refunds
    SET status = 'approved',
        updated_at = pg_catalog.now()
    WHERE id = p_refund_id
      AND status = 'requested';

    IF NOT FOUND THEN
        RETURN 'conflict';
    END IF;

    UPDATE public.orders
    SET status = 'refunded',
        updated_at = pg_catalog.now()
    WHERE id = v_refund.order_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION '연결된 주문 상태를 갱신하지 못했습니다.'
            USING ERRCODE = 'P0001';
    END IF;

    RETURN 'approved';
END;
$function$;

REVOKE ALL ON FUNCTION public.approve_refund(uuid)
FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.approve_refund(uuid)
TO service_role;

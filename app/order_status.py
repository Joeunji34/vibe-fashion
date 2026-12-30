ORDER_STATUS_BADGES = {
    "pending": ("결제대기", "secondary"),
    "paid": ("결제완료", "primary"),
    "preparing": ("상품준비중", "primary"),
    "shipped": ("배송중", "info"),
    "delivered": ("배송완료", "success"),
    "refund_requested": ("환불신청 검토중", "warning"),
    "refunded": ("환불완료", "warning"),
    "cancelled": ("주문취소", "danger"),
}

ORDER_STATUS_TRANSITIONS = {
    "paid": "preparing",
    "preparing": "shipped",
    "shipped": "delivered",
}

REFUND_STATUS_BADGES = {
    "requested": ("검토중", "refund-status-requested"),
    "approved": ("승인됨", "text-bg-success"),
    "rejected": ("반려됨", "text-bg-secondary"),
}

REFUND_CATEGORIES = (
    "단순변심",
    "상품불량",
    "배송오류",
    "사이즈불일치",
    "기타",
)

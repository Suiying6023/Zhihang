"""Manual outbound messaging adapter."""
from app.domain import DeliveryReceipt


class ManualMessagingPort:
    async def send_message(self, opportunity_id: str, text: str, lane: str, *,
                           idempotency_key: str) -> DeliveryReceipt:
        return {"ok": False, "reason": "manual"}

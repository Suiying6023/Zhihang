BEGIN;

ALTER TABLE events
    ADD COLUMN claim_until timestamptz,
    ALTER COLUMN dedup_key TYPE varchar(512);

UPDATE events AS e
SET dedup_key = 'inbound:' || m.opportunity_id || ':' || m.platform_msg_id
FROM messages AS m
WHERE m.direction = 'inbound' AND m.platform_msg_id IS NOT NULL
  AND e.type = 'hr_message' AND e.entity_id = m.opportunity_id
  AND e.dedup_key = 'inbound:' || m.id
  AND NOT EXISTS (
      SELECT FROM events
      WHERE dedup_key = 'inbound:' || m.opportunity_id || ':' || m.platform_msg_id
  );

COMMIT;

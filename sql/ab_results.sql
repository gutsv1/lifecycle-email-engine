-- One row per variant: emails sent, and how many of them got at least one click.
-- Clicks, not opens: mail privacy features open messages automatically.
SELECT s.variant,
       COUNT(*)        AS sent,
       COUNT(c.send_id) AS clicked
FROM sends s
LEFT JOIN (SELECT DISTINCT send_id FROM events WHERE type = 'clicked') c ON c.send_id = s.id
WHERE s.flow = :flow AND s.step = :step AND s.status = 'sent'
GROUP BY s.variant
ORDER BY s.variant;

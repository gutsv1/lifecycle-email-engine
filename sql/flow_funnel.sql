-- Per flow and step: sends, clicks, unsubscribes, and the share of the previous step that got this far.
WITH per_step AS (
  SELECT s.flow, s.step,
         COUNT(DISTINCT s.id) AS sent,
         COUNT(DISTINCT CASE WHEN e.type = 'clicked'      THEN s.id END) AS clicked,
         COUNT(DISTINCT CASE WHEN e.type = 'unsubscribed' THEN s.id END) AS unsubscribed
  FROM sends s LEFT JOIN events e ON e.send_id = s.id
  WHERE s.status = 'sent'
  GROUP BY s.flow, s.step
)
SELECT flow, step + 1 AS step, sent, clicked, unsubscribed,
       ROUND(100.0 * clicked / sent, 1) AS click_pct,
       ROUND(100.0 * sent / LAG(sent) OVER (PARTITION BY flow ORDER BY step), 1) AS reached_from_previous_pct
FROM per_step
ORDER BY flow, step;

-- How each enrolment ended.
SELECT flow, status, COUNT(*) AS contacts,
       ROUND(100.0 * COUNT(*) / SUM(COUNT(*)) OVER (PARTITION BY flow), 1) AS pct
FROM enrollments
GROUP BY flow, status
ORDER BY flow, status;

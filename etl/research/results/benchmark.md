# Результаты бенчмарка

| сценарий | p50_ms | p95_ms | p99_ms | mean_ms | rps |
|---|---|---|---|---|---|
| pg:user_likes | 3.16 | 3.78 | 5.47 | 3.3 | 4854.84 |
| pg:film_likes_count | 3.65 | 7.79 | 18.5 | 4.38 | 3653.89 |
| pg:film_avg_score | 3.99 | 7.52 | 25.19 | 4.73 | 3382.71 |
| pg:user_bookmarks | 3.0 | 3.72 | 4.33 | 3.07 | 5206.79 |
| pg:realtime_write_read | 5.85 | 7.88 | 10.09 | 6.11 | 2617.0 |
| mongo:user_likes | 14.69 | 24.9 | 34.12 | 15.35 | 1042.4 |
| mongo:film_likes_count | 8.87 | 17.78 | 47.27 | 10.45 | 1530.62 |
| mongo:film_avg_score | 513.88 | 1514.7 | 3397.88 | 669.85 | 23.89 |
| mongo:user_bookmarks | 11.67 | 18.55 | 22.74 | 11.98 | 1335.99 |
| mongo:realtime_write_read | 22.55 | 35.49 | 42.11 | 23.4 | 683.87 |

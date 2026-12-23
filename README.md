cat > README.md << 'EOF'
# omega-collector

Сборщик публичных данных о коэффициентах (h2h) и расписании матчей.
Пишет append-only логи в `data/`: тики кэфов по источникам, бэкфилл
закрывающих линий, связки матчей (`match_links.jsonl`), расписания
(`tipoffs.jsonl`, `schedule.jsonl`), пул вселенной (`armed_universe.jsonl`),
результаты (`results_*.jsonl`).

Запуск — GitHub Actions: `cron-odds` (каждые 5 минут), `collect` (каждые
30 минут), `probe-espn` (вручную), `tests` (по пушу).

Целостность: `validate_odds_store.py` — гейт перед коммитом. История
append-only, решений об удалении или перезаписи строк не принималось.
EOF
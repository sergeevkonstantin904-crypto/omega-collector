# omega-collector

Коллектор спортивных новостей OMEGA v2: чистые парсеры без сети, дедупликация,
хеш-цепочка целостности хранилища, health-журнал, транслит-очередь.

## Состав
- `core/` — schema (хеш-цепочка GENESIS -> prev/row_sha), dedup, tier_rules, health
- `parsers/` — 6 источников: sportsru, bbref, championat, sportsexpress, telegram, vtb
- `nlp/` — классификация событий и транслитерация имён
- `fixtures/` — 9 фикстур для демо-прогона
- `tests/run_tests.py` — SMOKE-набор + контракты SC-1..SC-10
- `validate_store.py` — валидатор хранилища
- `.github/workflows/` — tests.yml (тесты), collect.yml (сбор по расписанию)

## Быстрый старт

    python run_collect.py --demo
    python validate_store.py data/records.jsonl
    python tests/run_tests.py

## Эталонный демо-прогон

    SUMMARY collect demo ok=8 new=15 err=1 dup=1

ok=8 — восемь фикстур отработали; err=1 — bad_sportsru.html уходит в health
(parse_error), в хранилище не попадает; dup=1 — телеграм-дубль отброшен;
new=15 — новых записей. Второй прогон идемпотентен: new=0, dup=16.

Хранилище: data/records.jsonl; журнал: data/health.jsonl;
транслит-очередь: data/translit_pending.txt (только кириллические имена
без известного соответствия, например Ерёмин, Климченко; Швед -> Shved
маппится в known_match и в очередь не попадает).

Важно: «не в заявке» классифицируется как roster_out — отрицания проверяются
раньше общего паттерна заявки. Это же правило зашито в classify_vtb.

# SETUP — развёртывание omega-collector в GitHub

## Шаг 1. Заливка файлов
1. Открой распакованную папку `omega_collector` в проводнике.
2. Вид -> включи «Скрытые элементы» (папка `.github` начинается с точки).
3. Ctrl+A (файлы И папки) -> перетащи в поле загрузки репозитория.
4. Проверь список: 25 файлов, пути вида `.github/workflows/tests.yml`,
   `core/schema.py` — без лишнего префикса папки.
5. Commit changes (summary: `initial: omega_collector_v2`).

## Шаг 2. Actions
1. Вкладка Actions -> слева появятся `tests` и `collect`.
2. Запусти `tests`: Run workflow -> main. Ожидание в логе:
   `COLLECTOR SMOKE: 58/58 (failed=0)` и `SC: 10/10`.
   Другие числа — дефект: пришли хвост лога.

## Шаг 3. Сбор
`collect` запускается вручную или по расписанию (каждые 30 минут):
делает демо-прогон, валидирует хранилище и коммитит `data/records.jsonl`.

## Шаг 4. Локальная проверка
    python run_collect.py --demo        # SUMMARY collect demo ok=8 new=15 err=1 dup=1
    python validate_store.py data/records.jsonl   # VALIDATION OK n=15
    python tests/run_tests.py           # COLLECTOR SMOKE: 58/58 (failed=0), SC: 10/10

# -*- coding: utf-8 -*-
"""omega-collector K3.1-M: конвертер records -> контракт availability ядра R8.4 (K5.3).

Аддитивный модуль сборщика. Ядро OMEGA не трогается вообще (эталон
omega10_r8_4.txt, SHA e56ae833...14cb6, 298 чеков); схема records.jsonl,
_absorb, валидатор, хеш-цепочка не меняются; сетевых источников не добавляется;
полей сверх списка в п.1 ТЗ не изобретается.

Контракт ядра (дословно из эталона R8.4):
    availability_features(records, home_club, away_club) -> {home_score, away_score,
        home_n, away_n, diff}
Из записи ядром читаются ТОЛЬКО: club (совпадение с home_club/away_club),
tier (int, не bool, in {1,2}; TIER_WEIGHT={1:1.0, 2:0.7}), availability (str in
{"out","doubtful"}; AVAIL_WEIGHT={"out":1.0,"doubtful":0.7}). Вес записи =
TIER_WEIGHT[tier] * AVAIL_WEIGHT[availability]. Грязная запись
(tier=4, чужой клуб, None) - ПРОПУСК в ядре, не ValueError. Обратная сторона
контракта: конвертер обязан гарантировать, что всё, что он отдал, ядром НЕ
пропускается по типу - BRIDGE-7 (tier in (1,2), availability in ("out","doubtful")).

Маппинг availability (K5.3, обоснование возврата roster_in/прочих как None):
    injury   -> "out"; если текст содержит «под вопросом» или "questionable"
                (без учёта регистра) -> "doubtful"
    roster_out -> "out"
    roster_in и любой другой event_type -> None
Возврата None для roster_in нет в AVAIL_WEIGHT ядра: AVAIL_WEIGHT держит веса
НЕДОСТУПНОСТИ ("out"/"doubtful"); возврат (roster_in = «игрок доступен») - не
недоступность, веса не имеет и в ядро не идёт. Это не «потеря данных», а
разделение смыслов: запись о доступности конвертируется, запись о возврате -
нет (в availability.jsonl не попадает; остаётся в records.jsonl, схема не
меняется). K5.3: конвертер отдаёт только то, что ядро умеет взвесить.

Детерминизм: два вызова convert_records с одними аргументами дают байт-
одинаковый вывод (BRIDGE-4). Порядок ключей dict фиксированный (п.1 ТЗ),
порядок записей сохраняется фильтром None (порядок входа -> порядок выхода),
пустой вход -> [] (BRIDGE-6).

K3.5-fix4: в проекцию переносится поле league (из records -> availability,
default "" если пусто/нет), схема availability расширена полем league и
полем schema_version (константа AVAILABILITY_SCHEMA_VERSION=2; строки без
schema_version читаются как версия 1 — обратная совместимость через
отсутствие поля, отдельный миграционный код не нужен, availability
пересобирается на следующем collect).

Известные ограничения (docstring + отчёт; НЕ чинить в этой итерации):
  1. club пуст у живых записей -> ядро пропустит по контракту «грязное -
     пропуск». Записи копятся в availability.jsonl без вклада; вклад появится
     после извлечения клуба из текста (отдельная итерация). Конвертер пустой
     club НЕ отбрасывает: запись легитимна как «инсайд без привязки», пропуск -
     поведение ядра, не конвертера (п.1 ТЗ).
  2. match_links нет -> порог активации ARMED N7 (>=100 матчей с match_links)
     недостижим; связка записей с фикстурами - следующая итерация.
  3. source_url пуст - референс добавим, когда источники начнут отдавать URL
     заголовков.

Чистые функции: без сети, без времени. ts_collected передаётся аргументом
(utcnow() берётся в run_collect.py в момент проекции, не здесь).
"""

TIER_BY_SOURCE = {
    "vtb": 1,
    "telegram": 1,
    "sportsru": 2,
    "championat": 2,
    "sportsexpress": 2,
    "bbref": 2,
}

# K3.5-fix4: версия схемы availability. Базовая версия 1 — состояние без
# league; версия 2 добавляет league и schema_version. Строка без поля
# schema_version читается как версия 1 (отсутствие поля = совместимость).
AVAILABILITY_SCHEMA_VERSION = 2

# Ключи выхода в фиксированном порядке (детерминизм сериализации, п.1 ТЗ).
_OUT_KEYS = ("club", "league", "tier", "availability", "player", "source",
             "ts_published", "ts_collected", "dedup_key", "text",
             "schema_version")

_DOUBTFUL_MARKERS = ("под вопросом", "questionable")


def _availability_from(rec: dict) -> str | None:
    """Маппинг event_type -> availability ядра ("out"/"doubtful"), иначе None.

    injury -> "out", но текст с «под вопросом»/questionable (без регистра)
    -> "doubtful"; roster_out -> "out"; roster_in и любой другой event_type
    -> None (возврата нет в AVAIL_WEIGHT - вес недоступности; K5.3).
    """
    text = (rec.get("text") or "")
    text_lower = text.lower()
    event = rec.get("event_type")
    if event == "injury":
        if _DOUBTFUL_MARKERS[0] in text_lower or _DOUBTFUL_MARKERS[1] in text_lower:
            return "doubtful"
        return "out"
    if event == "roster_out":
        return "out"
    return None


def convert_record(rec: dict, ts_collected: str) -> dict | None:
    """Одна запись records-схемы -> запись контракта ядра, или None.

    Вход (records-схема): source, event_type, player, team, league, ts, text,
    text_hash. Выход (фиксированный порядок ключей):
        club=rec["team"], league=rec["league"] (default ""), tier (из
        TIER_BY_SOURCE), availability (маппинг), player, source,
        ts_published=rec["ts"], ts_collected, dedup_key=text_hash, text,
        schema_version=AVAILABILITY_SCHEMA_VERSION.
    Фильтры (None - запись не конвертируется, не ошибка):
      - источник не из TIER_BY_SOURCE -> None (BRIDGE-3);
      - event_type не даёт availability (roster_in и прочие) -> None (K5.3).
    Гварды:
      - пустой player -> ValueError (в records такие не попадают, гвард
        обязателен, BRIDGE-5);
      - пустой club НЕ отбрасывается: легитимный «инсайд без привязки», ядро
        пропустит по контракту совпадения клуба (поведение ядра, не конвертера).
    """
    player = rec.get("player")
    if not player:
        raise ValueError("empty player")
    source = rec.get("source")
    tier = TIER_BY_SOURCE.get(source)
    if tier is None:
        return None
    availability = _availability_from(rec)
    if availability is None:
        return None
    return {
        "club": rec.get("team", ""),
        "league": rec.get("league") or "",
        "tier": tier,
        "availability": availability,
        "player": player,
        "source": source,
        "ts_published": rec.get("ts", ""),
        "ts_collected": ts_collected,
        "dedup_key": rec.get("text_hash", ""),
        "text": rec.get("text", ""),
        "schema_version": AVAILABILITY_SCHEMA_VERSION,
    }


def convert_records(records: list, ts_collected: str) -> list:
    """Список records -> список записей контракта ядра.

    Фильтр None (порядок сохраняется), пустой вход -> [] (BRIDGE-6).
    Два вызова с одними аргументами - байт-одинаковый вывод (BRIDGE-4):
    порядок ключей фиксирован, порядок записей сохраняется, время передаётся
    аргументом (внутри нет сети/времени).
    """
    out = []
    for rec in records:
        try:
            c = convert_record(rec, ts_collected)
        except ValueError:
            # Гвард пустого player обязателен (BRIDGE-5): запись из records-
            # схемы с пустым player не конвертируется. convert_records -
            # фильтр контракта, не валидатор хранилища; молча ронять весь
            # прогон из-за одной записи нельзя - пропускаем запись.
            c = None
        if c is not None:
            out.append(c)
    return out

# План

## Поток данных

```text
CSV (история) ─┐
ESPN (карды)  ─┼─> GitHub Actions: ingest -> news -> predict ─> Postgres ─> FastAPI ─> React
RSS, Bluesky  ─┘   (здесь torch и transformers)                (Neon)    (без torch)
```

## Схема БД

У всех таблиц `id` — первичный ключ. `?` означает «может быть NULL».

| Таблица | Поля | Уникальность |
| --- | --- | --- |
| `events` | name, starts_at, location?, ufcstats_url?, espn_id?, status | ufcstats_url; espn_id |
| `fighters` | name, ufcstats_url?, espn_id?, height_cm?, reach_cm?, stance?, birth_date?, weight_lbs?, is_debutant, feature_vector? (JSONB) | ufcstats_url; espn_id |
| `fighter_aliases` | fighter_id, alias (нормализованный), source | (alias, fighter_id) |
| `fights` | event_id, fighter_a_id, fighter_b_id, winner_id?, weight_class?, scheduled_rounds?, method?, end_round?, end_time?, status, ufcstats_url?, espn_id? | ufcstats_url; (event_id, fighter_a_id, fighter_b_id) |
| `fight_stats` | fight_id, fighter_id, round, knockdowns, sig_landed, sig_attempted, td_landed, td_attempted, sub_attempts, reversals, control_seconds?, удары по зонам и позициям | (fight_id, fighter_id, round) |
| `news_items` | url, title, source, kind (`news` / `post`), published_at, summary | url |
| `news_signals` | news_item_id, fighter_id, sentiment, event_type?, score | (news_item_id, fighter_id, event_type), NULL считается равным NULL |
| `model_versions` | kind, created_at, weights (BYTEA), metrics (JSONB), is_active | одна активная |
| `predictions` | fight_id, model_version_id, created_at, p_a_stats, p_a_final, method_probs, factors, news_shifts (JSONB), frozen_at? | fight_id |

Решения:
- **Порядок бойцов.** `fighter_a_id < fighter_b_id` (ограничение CHECK). Порядок углов из источника не сохраняется и не может попасть в модель.
- **Статусы боя:** `scheduled`, `completed`, `cancelled`. DQ и No Contest: `completed`, `winner_id` пустой, `method` хранит причину.
- **Замена соперника:** старая пара получает `cancelled`, новая становится новой строкой. Бой отменяется, только если ответ ESPN прошёл проверку схемы и турнир в нём есть.
- **Связь ESPN и CSV:** турнир ищется по дате ±1 день (у ESPN время в UTC) и паре бойцов, а не по названию.
- **Тёзки:** имя и весовая категория. Если вариантов всё равно несколько, запись идёт в лог и не склеивается.
- **Прогноз:** одна строка на бой, перезаписывается до начала турнира. После `frozen_at` не меняется.
- **`/compare`:** API считает линейную модель из весов и `feature_vector`. Если победит сеть, добавится таблица заранее посчитанных пар.

## Файлы

```text
docker-compose.yml          Postgres для разработки
.env.example
backend/
  pyproject.toml            группы зависимостей: api (основная), ml, dev
  alembic.ini
  app/    main.py  db.py  models.py  schemas.py  queries.py
  ingest/ __main__.py  history.py  upcoming.py  names.py  news.py  posts.py
  ml/     __main__.py  features.py  elo.py  models.py  train.py  predict.py
          text_model.py  news_rules.py
  migrations/
  tests/  test_names.py  test_ingest.py  test_features.py  test_models.py
          test_news_rules.py  test_api.py  fixtures/
frontend/
  src/    main.tsx  api.ts  schema.d.ts (генерируется)  tokens.css
          pages/ Event  Fight  Compare  Accuracy
          components/
.github/workflows/          ci.yml  daily.yml  results.yml  retrain.yml
docs/                       research.md  plan.md
```

## Модели (этап 2)

1. **Elo:** обновляется по порядку дат.
2. **Линейная:** `logit = w · (x_a − x_b)` без свободного члена, поэтому `P(A,B) + P(B,A) = 1` выполняется всегда.
3. **Сиамская сеть:** `logit = g(e_a, e_b) − g(e_b, e_a)`; способ победы считается из симметричной части.

Сравнение по годам walk-forward, температура подбирается на последнем году перед тестовым. В таблицу добавляются ориентиры из `research.md`: фаворит букмекеров 65,5–68,6 %, «всегда решение» 49,7 %.

## Риски

| Риск | Что делаем |
| --- | --- |
| ESPN изменит ответ | Проверка через Pydantic, при ошибке workflow падает, старые данные остаются |
| CSV перестанут обновлять | Проверка даты последнего боя, предупреждение в `/health` |
| Bluesky потребует вход | Посты пропускаются с записью в лог, новости работают дальше |
| Мало примеров на тип события | Тип с precision ниже 0,7 не влияет на прогноз |

## Нужно решение

1. **Docker** на компьютере не найден, без него `docker-compose.yml` не запустить. Предложение: установить Docker Desktop или OrbStack.
2. **RSS MMA Fighting** хранит около 14 часов. Предложение: собирать новости каждые 6 часов вместо одного раза в день.
3. **GDELT** ненадёжен. Предложение: не подключать, хватит трёх RSS и Bluesky.
4. **Bluesky** сейчас отдаёт поиск без входа. Предложение: начать без App Password.
5. **Зависимости сверх списка:** `uvicorn` (запуск API), `openapi-typescript` (типы из OpenAPI), `eslint` с `typescript-eslint` (линтер фронтенда).

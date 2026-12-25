# План

## Поток данных

```text
CSV (история) ─┐
Wikipedia     ─┼─> GitHub Actions: ingest -> news -> predict ─> Postgres ─> FastAPI ─> React
RSS, Bluesky  ─┘   (здесь torch и transformers)                (Neon)    (без torch)
```

## Схема БД

У всех таблиц `id` — первичный ключ. `?` означает «может быть NULL».

| Таблица | Поля | Уникальность |
| --- | --- | --- |
| `events` | name, event_date, location?, status, ufcstats_url?, wiki_page_id?, updated_at | ufcstats_url; wiki_page_id |
| `fighters` | name, ufcstats_url?, height_cm?, reach_cm?, stance?, birth_date?, weight_lbs?, feature_vector? (JSONB) | ufcstats_url |
| `fighter_aliases` | fighter_id, alias (нормализованный), source | (alias, fighter_id) |
| `fights` | event_id, fighter_a_id, fighter_b_id?, winner_id?, weight_class?, scheduled_rounds?, method?, end_round?, end_time?, is_road_to_ufc, status, ufcstats_url? | ufcstats_url; (event_id, fighter_a_id, fighter_b_id), пока нет ufcstats_url |
| `fight_stats` | fight_id, fighter_id, round, knockdowns, sig_landed, sig_attempted, td_landed, td_attempted, sub_attempts, reversals, control_seconds?, удары по зонам и позициям | (fight_id, fighter_id, round) |
| `news_items` | url, title, source, kind (`news` / `post`), published_at, cited_source?, summary? | url |
| `news_signals` | news_item_id, fighter_id, sentiment, event_type?, score | (news_item_id, fighter_id, event_type), NULL считается равным NULL |
| `model_versions` | kind, created_at, weights (BYTEA), metrics (JSONB), is_active | одна активная |
| `predictions` | fight_id, model_version_id, created_at, p_a_stats, p_a_final, method_probs, factors, news_shifts (JSONB), frozen_at? | fight_id |

Решения:
- **Порядок бойцов.** `fighter_a_id < fighter_b_id` (ограничение CHECK). Порядок углов из источника не сохраняется и не может попасть в модель.
- **Статусы боя:** `scheduled`, `completed`, `cancelled`. DQ и No Contest: `completed`, `winner_id` пустой, `method` хранит причину.
- **Ближайшие карды:** MediaWiki API `en.wikipedia.org`, два запроса в день: список турниров и все их страницы сразу. Ответ за день сохраняется в `backend/data/`, повторный запуск сеть не трогает. ESPN и ufc.com остаются запасными, кода для них нет.
- **Турнир** узнаётся по `wiki_page_id`: страницы переименовывают.
- **Дата без времени.** Википедия даёт только местную дату. Поэтому прогноз замораживается за сутки до неё (00:00 UTC предыдущего дня): турнир в Сиднее 7 февраля по UTC начинается ещё 6-го.
- **Число раундов** Википедия не пишет. Пять раундов у главного и титульных боёв, три у остальных в карде, пусто в разделе «Announced bouts».
- **Замена соперника:** старая пара получает `cancelled`, новая становится новой строкой. Когда вместо TBD назван соперник, обновляется та же строка. Бой с TBD прогноза не получает.
- **Пустая или сломанная страница** ничего не меняет в сохранённом карде.
- **Одна пара дважды за вечер:** так было в 1997 году (Sakuraba и Silveira), поэтому прошедшие бои различаются по URL. Статистика этих двух боёв в CSV неразличима и не загружается.
- **Связь карда и CSV:** турнир ищется по дате ±1 день, бой по паре бойцов.
- **Возраст** считается от даты рождения до даты боя.
- **Тёзки:** имя, весовая категория и возраст на дату боя. Одного веса мало: два Jean Silva в лёгком весе различаются только возрастом. Если вариантов всё равно несколько, запись идёт в лог и не склеивается.
- **Имена:** алиасы лежат в `backend/ingest/aliases.csv`. Если профиля нет, боец создаётся без профиля, бой сохраняется.
- **Дебютант:** тот, у кого нет ни одного боя в результатах. Отсутствие профиля ничего не значит. Вычисляется запросом к `fights`, отдельного поля нет, чтобы оно не устаревало.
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
          aliases.csv
  ml/     __main__.py  features.py  elo.py  models.py  train.py  predict.py
          text_model.py  news_rules.py
  migrations/
  tests/  test_names.py  test_ingest.py  test_features.py  test_models.py
          test_news_rules.py  test_api.py  fixtures/
frontend/
  src/    main.tsx  api.ts  schema.d.ts (генерируется)  tokens.css
          pages/ Event  Fight  Compare  Accuracy
          components/
.github/workflows/          ci.yml  daily.yml  news.yml  results.yml  retrain.yml
docs/                       research.md  plan.md
```

## Модели (этап 2)

1. **Elo:** обновляется по порядку дат.
2. **Линейная:** `logit = w · (x_a − x_b)` без свободного члена, поэтому `P(A,B) + P(B,A) = 1` выполняется всегда.
3. **Сиамская сеть:** `logit = g(e_a, e_b) − g(e_b, e_a)`; способ победы считается из симметричной части.

Сравнение по годам walk-forward, температура подбирается на последнем году перед тестовым. В таблицу добавляются ориентиры из `research.md`: фаворит букмекеров 65,5–68,6 %, «всегда решение» 49,7 %.

## Новости (этап 3)

- **Сводка** (`news_items.summary`) собирается по шаблону из источника, бойца и типа события: «По данным MMA Fighting, Иван Иванов: травма». Нейросеть текст не пишет, описание из RSS не копируется и не сохраняется.
- **Подтверждение** скандала или юридической истории: события одного типа об одном бойце от двух разных изданий, между публикациями не больше 7 дней. До подтверждения событие не показывается и на прогноз не влияет. Посты не считаются.
- **Перепечатки:** при загрузке в заголовке и описании RSS ищется ссылка на другое издание («via», «according to», «first reported by» и адрес сайта). Найденное издание пишется в `cited_source`. Если вторая новость ссылается на первое издание или обе ссылаются на одно и то же, это один источник. Ограничение: перепечатку без ссылки в RSS так не обнаружить.

## Расписание (этап 5)

| Workflow | Когда (UTC) | Шаги |
| --- | --- | --- |
| `daily.yml` | раз в день | карды, новости, прогнозы |
| `news.yml` | каждые 6 часов | новости, прогнозы |
| `results.yml` | воскресенье и понедельник | результаты, статистика, сверка прогнозов |
| `retrain.yml` | раз в месяц | переобучение и сравнение |
| `ci.yml` | каждый push | тесты и линтеры |

Все workflow, которые пишут в БД, входят в одну группу `concurrency` и не идут одновременно. Модель mDeBERTa хранится в `actions/cache`, ключ — ревизия модели. GitHub удаляет кэш после 7 дней без обращений, запуск каждые 6 часов его удерживает.

## Сайт (этап 4)

В подвале: «Данные обновлены: дата» (самое позднее `events.updated_at`) и ссылка на Википедию с указанием лицензии CC BY-SA.

## Риски

| Риск | Что делаем |
| --- | --- |
| Изменится разметка Википедии | Страница с ошибкой разбора пропускается с записью в лог, её старый кард остаётся |
| CSV перестанут обновлять | Проверка даты последнего боя, предупреждение в `/health` |
| Bluesky потребует вход | Посты пропускаются с записью в лог, новости работают дальше |
| Мало примеров на тип события | Тип с precision ниже 0,7 не влияет на прогноз |

## Принятые решения

1. Локальный Postgres работает в Docker.
2. Новости собираются каждые 6 часов: RSS MMA Fighting хранит около 14 часов.
3. GDELT не подключаем.
4. Bluesky без App Password. Если вход потребуют, посты пропускаются с записью в лог.
5. Зависимости сверх списка: `uvicorn`, `openapi-typescript`, `eslint` с `typescript-eslint`.

# Безопасный ввод общих AI-исполнителей

Статус: подготовлено для изолированной приёмки. Включение workers/scheduler
на рабочем окружении, изменение рабочих записей и развёртывание требуют
отдельного согласования владельца. Эта доработка не выполняет переключение.

## Маршруты

| Назначение | Очередь | Роль процесса |
| --- | --- | --- |
| Выполнение AgentRun, аналитик, knowledge, планы и иллюстрации | `ai_execution` | `ai` |
| Discovery, dispatch и восстановление | `ai_orchestration` | `ai_control` |
| Явный isolated_ai_execution, включая аналитика | `ai_isolated` | отдельный изолированный worker |

`ai`, `ai_control`, `ai_live_test` и `metrics` остаются в read-only диагностике.
Они исключены из `task_queues`; `task_create_missing_queues=false` запрещает
случайный запуск даже с явным `--queues=ai`. Накопленные сообщения не копируются,
не удаляются и не повторяются. Обычный worker не подписывается на `ai_isolated`.
Процесс изолированной приёмки должен указывать именно `--queues=ai_isolated`.

Финальная проверка authorization: [исправление queue-to-claim и отмены Planner](acceptance/pr109-authorization-hardening-2026-12-02.md).
Новые generic runs сохраняют frozen intent/tools; claim повторно проверяет
текущую связь и разрешения. Planner требует application-owned authorization
snapshot; старый planner run без него fail-closed, а не replay. Это не меняет
правило сохранения исторических сообщений и не разрешает их доставку.

Для специализированного аналитика также проверяются отмена/отзыв текущего
разрешения перед запросом, repair и финализацией; queued cancellation остаётся
no-op. Порядок блокировок и совместимость audit FK с retry/review описаны в
[analyst authorization follow-up](acceptance/analyst-authorization-followup-2026-12-02.md).

API/producers и workers необходимо переключать как одну согласованную версию:
старая версия продолжит отправлять сообщения в прежние очереди. Наличие роли
`ai` в heartbeat не доказывает подписку на `ai_execution`; проверяются реальные
имена очередей consumer и SHA сборки.

## Автоматика и область кампаний

`AI_AUTOMATION_ENABLED=false` по умолчанию выключает AI beat schedule. Даже
доставленная control-задача немедленно завершается без открытия БД. Ручной
запуск пользователя продолжает работать через новую очередь исполнения.

После разрешения изолированной репетиции:

```dotenv
AI_AUTOMATION_ENABLED=true
AI_AUTOMATION_CAMPAIGN_IDS=<UUID изолированной кампании>
```

Список принимает UUID через запятую; некорректный UUID останавливает запуск.
Discovery, dispatcher, восстановление зависших RUNNING и повторная доставка
неотправленных QUEUED выбирают только задачи перечисленных кампаний. При такой
области глобальное восстановление knowledge indexing и creative generation
выключено, поскольку оно не разделяет границу задач кампаний.

**Пустой список при enabled=true включает все кампании**, в том числе старые
READY и зависшие записи. Поэтому новый Redis queue сам по себе недостаточен:
до широкого включения нужен read-only обзор существующих задач/запусков и
явное решение владельца об их судьбе. Отключение automation не отменяет уже
отправленные execution-задачи. Остановка вводимого worker/scheduler и возврат
`AI_AUTOMATION_ENABLED=false` оставляет сообщения и БД сохранными.

Control worker и AI scheduler не получают `OPENAI_API_KEY`,
`OPENAI_VECTOR_STORE_ID` и credentials публикаций/метрик. Ошибочная выдача
OpenAI capabilities вызывает fail-fast. Только execution worker получает
модель и ключ; публикационные credentials ему запрещены.

## Порядок будущего рабочего ввода

1. Зафиксировать SHA кандидата и PASS CI/изолированной приёмки; убедиться,
   что рабочие 11 служб и business readiness сохранены.
2. Read-only зафиксировать длины и контрольные отпечатки исторических очередей,
   существующие READY/RUNNING/QUEUED, проверить отсутствие посторонних consumers.
3. Подготовить согласованный запуск execution/control/beat той же сборки,
   с отдельными credentials и campaign allowlist. Не монтировать publish tokens.
4. Получить согласование владельца на конкретный набор процессов/кампаний.
5. Проверить реальные active queues, ограниченный discovery → dispatch →
   сохранённый analysis, отсутствие внешних публикаций и неизменность истории.
6. Широкое включение, разбор старых задач или возврат требуют отдельного решения;
   никаких purge/flush, миграций сообщений или автоматической очистки истории.

Регрессия: `test_ai_commissioning.py`, `test_celery_routing.py`,
`test_worker_config.py`, `test_scheduler_recovery.py`,
`test_executor_availability.py`, `test_performance_analysis.py`.
Тесты с PostgreSQL допускаются только в выделенной `*_test` БД.

## Доказательства изолированной приёмки 2026-12-01

- Общая backend-регрессия: **380 PASS**, включая discovery завершённого
  эксперимента без новых snapshot IDs; PostgreSQL `ai_acceptance_regression_test`,
  Redis logical DB 15. Результат зафиксирован координатором приёмки.
- Mypy: **206 source files PASS**; Ruff check: **PASS**. Финальный
  `test_scheduler_recovery.py` дополнительно отформатирован на host;
  `ruff format --check` этого файла: **PASS**.
- Linux unit contracts: `test_runtime_admission_drill.py` **26 PASS**,
  `test_migration_apply_runtime.py` **10 PASS**. Проверены актуальные canary
  routes и запрет считать migration source спокойным при сообщениях новых
  очередей, включая приоритеты 0/3/6/9. Docker/DB в этих unit tests не меняются.
- Read-only наблюдение lab в `2026-12-01T19:51:57Z`: execution/control/beat
  работают без перезапусков; mount `/workspace` только для чтения.
  Worker heartbeat свежий: `ai` читает только `ai_execution`,
  `ai_control` — только `ai_orchestration`; AI scheduler не consumer.
- В lab по одному синтетическому сообщению сохранено в `ai`, `ai_control`,
  `ai_live_test`. Новые AI queues пусты на момент наблюдения. Это проверка
  изолированной истории; она не разрешает работу с рабочими сообщениями.
- Campaign fence lab: `e0e9937f-11f5-4817-b51e-840912d677bf`.
  Execution имеет OpenAI key; control/beat не имеют OpenAI key/vector store,
  Telegram/VK publish credentials и provider metrics credentials. Только
  execution подключён также к outbound-сети; control/beat — к lab core.

Приёмка использует read-only mount рабочей копии. Финальный SHA коммита,
immutable image ID и GitHub CI связываются с кандидатом в итоговом release
manifest после подготовки PR; имя lab image не является выпуском.

## Конкретная спецификация предлагаемого рабочего ввода

Это спецификация для согласования, команды запуска не выполнялись.
Текущая топология подтверждена read-only: рабочие 11 служб запущены;
PostgreSQL/Redis находятся в external network `iteam_windows_transfer_default`.

| Параметр | Значение предлагаемого ввода |
| --- | --- |
| Отдельный Compose project | `iteam_windows_ai` |
| Подготавливаемый manifest | `windows/compose.ai-runtime.json`, только три AI-сервиса |
| Версия | backend immutable image ID финального candidate SHA; одинаковые `BUILD_SHA` у трёх процессов |
| Execution | `celery -A app.workers.celery_app:celery_app worker --loglevel=INFO --queues=ai_execution --concurrency=1` |
| Control | `celery -A app.workers.celery_app:celery_app worker --loglevel=INFO --queues=ai_orchestration --concurrency=1` |
| Scheduler | `celery -A app.workers.celery_app:celery_app beat --loglevel=INFO --schedule=/tmp/ai-celerybeat-schedule` |
| Сети | existing `iteam_windows_transfer_default`; новая outbound-сеть только для execution |
| Ports, рабочие volumes, исходники | не добавляются/не монтируются |
| Существующие службы | не пересоздаются и не останавливаются этим manifest |

Общий закрытый env содержит только необходимые DB/Redis подключения,
`APP_ENV=production`, `RUNTIME_ADMISSION_MODE=active`, SHA и явный campaign
allowlist. Ключ и параметры OpenAI передаются отдельным env только execution.
У всех трёх очищаются Telegram/VK credentials публикаций/метрик и выставляется
`STUDIO_WORDPRESS_PRODUCTION_ENABLED=false`; у control/beat дополнительно
пустые `OPENAI_API_KEY` и `OPENAI_VECTOR_STORE_ID`.

Перед запуском фиксируются SHA/image ID, UUID разрешённых кампаний и read-only
перечень их READY/RUNNING/неотправленных QUEUED. Fence ограничивает кампании,
но включает старые задачи внутри разрешённой кампании. Их обработка также
должна входить в решение владельца. Без такого решения automation остаётся
`false`; широкое включение с пустым allowlist не предлагается.

После согласования разрешённого набора работ запускаются только три новых
сервиса проекта `iteam_windows_ai`, automation включается только с указанными
UUID. Проверяются fresh heartbeat/queue names, сохранённый аналитический отчёт,
readiness и состояние прежних 11 служб, отпечатки исторических очередей.
Возврат: остановить только `ai_scheduler`, `ai_control_worker`, `ai_worker`
нового проекта и сохранить их сообщения/артефакты; без `down -v`, purge и flush.

Отдельное согласованное развёртывание backend/frontend требуется для новых
ручных producer routes и исправлений интерфейса. Старый рабочий backend
`74343da2fc3ada98b1fe52c3fd9815e10e29504b` продолжает писать ручные AI-запуски
в прежние очереди; запуск свежих workers не является миграцией этих сообщений.

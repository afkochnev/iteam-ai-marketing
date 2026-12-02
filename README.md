# iTeam AI Marketing Department

Историческая MVP-цепочка: Campaign → Strategy Approval → Knowledge → Article → Social Post
Pack, human approvals, revisions, automatic dispatch and resilience controls.

Production references: [deployment](docs/deployment.md), [security](docs/security.md),
[backup/restore](docs/backup-and-restore.md), [release checklist](docs/release-checklist.md),
[VK publishing](docs/vk-publishing.md) и [architecture](docs/architecture.md).

## Target architecture: iTeam Marketing OS

**Current production** продолжает работать по действующим runtime-контрактам и
[эксплуатационной документации](docs/normal-operations.md); PR-A0 не меняет runtime.
**Target architecture (Proposed)** описывает дальнейшее развитие Marketing OS:
DISCOVER → DECIDE → CREATE → DELIVER → MEASURE → LEARN.
Документы: [architecture-v2](docs/architecture-v2/) и [vision / Non-goals](docs/architecture-v2/vision.md),
[ADR 001–006](docs/adr/), [roadmap и открытые вопросы](docs/architecture-v2/roadmap.md).
Это проект архитектуры; его возможности не объявляются уже поставленными в production.

Основа web-приложения для управляемого AI-отдела маркетинга iTeam. Текущий production включает управляемые AI-задачи, базу знаний, версии и согласования контента, планирование и доставку в Telegram/VK, read-only метрики, анализ/оптимизацию и immutable release operations. Target architecture расширяет этот контур до Marketing OS, но не считается реализованной до отдельных PR, release и production acceptance.

## Архитектура

- `frontend`: Next.js + React + TypeScript.
- `backend`: FastAPI; здесь будут REST API, бизнес-логика и интеграции.
- отдельные Celery workers и schedulers для AI, publishing и metrics.
- `postgres`: основное хранилище будущих бизнес-сущностей.
- `redis`: broker/result backend фоновых задач.

## Требования

- Docker Engine с Docker Compose либо Python 3.12 и Node.js 22 для запуска без контейнеров.

## Режимы локальной эксплуатации

Используйте существующий `.env` и volumes; не копируйте example поверх рабочей конфигурации.

1. **Normal operations**: `./scripts/runtime-up.sh normal` — core, отдельные AI workers/scheduler, publishing workers/scheduler и metrics. Это разрешает autonomous AI execution и автоматическую отправку согласованных due публикаций при включённых providers.
2. **Maintenance**: `./scripts/runtime-up.sh maintenance` — останавливает AI/publishing/metrics и запускает только postgres/redis/backend/frontend. Перед maintenance дождитесь завершения текущих действий; неоднозначную доставку проверьте через reconciliation.

`./scripts/runtime-status.sh` показывает только service/state/health, без environment и secrets.
Все operational services используют `restart: unless-stopped`. Docker Desktop должен запускаться при входе в macOS; scripts не меняют настройки Mac. Явно остановленные контейнеры сами не возобновятся — для возврата используйте normal mode.

Frontend: http://localhost:3000; backend health: http://localhost:8000/health.
Вход через текущие credentials. Подробнее: [operator runbook](docs/normal-operations.md).

## Миграции и seed

Схема изменяется только через Alembic; приложение не вызывает `create_all()`.

```bash
docker compose exec backend alembic upgrade head
docker compose exec backend python -m app.seed
```

**Никогда не выполняйте `alembic downgrade base` в runtime/production.**
Проверка downgrade/upgrade разрешена только в отдельной базе тестов
(`*_test`), потому что downgrade может удалить таблицы и исторические строки;
последующий upgrade создаёт схему заново, но не восстанавливает данные.
Production-развёртывание выполняет только проверенный forward `alembic upgrade
head` после backup и review.

Для CI/test-only round-trip используйте явно заданную `DATABASE_URL` с именем,
оканчивающимся на `_test`.

Миграции последовательно создают пользователей, конфигурацию агентов, Campaigns, Tasks, AgentRuns и ToolCalls. Все миграции обратимы; актуальность ORM metadata проверяется командой `alembic check`.

## Authentication

Backend выпускает короткоживущий JWT с `sub` и `exp`, но JavaScript его не получает: токен хранится в `HttpOnly`, `SameSite=Lax` cookie. В production установите `COOKIE_SECURE=true` и используйте HTTPS. Logout удаляет cookie; blacklist не используется, поэтому уже выданный JWT остаётся криптографически валидным до истечения срока, но браузер после logout его больше не отправляет. Для чувствительных операций backend каждый раз загружает пользователя из БД и проверяет `is_active`.

Endpoints:

- `POST /api/v1/auth/login`
- `GET /api/v1/auth/me`
- `POST /api/v1/auth/logout`

## AI Agents

Система содержит четыре фиксированные конфигурационные роли: Marketing Director, Knowledge Keeper, Writer и SMM Manager. Конфигурация агента — prompt, model override, status, autonomy level, settings и tool permissions — хранится в PostgreSQL. Именно БД является будущим runtime source of truth.

Default prompts находятся в `backend/app/prompts/*.md` и используются только при первом создании агента. Команда:

```bash
docker compose exec backend python -m app.seed
```

- создаёт отсутствующие system agents;
- добавляет только отсутствующие default tools;
- не перезаписывает изменённые prompt, model, status, autonomy level или description;
- не включает обратно отключённые tools и не сбрасывает `requires_approval`/settings.

Admin может изменять конфигурацию и tool permissions на `/agents`; Manager имеет read-only доступ. Runtime использует сохранённые в БД prompt/model snapshots, но исполняемых tool-функций в текущей итерации ещё нет.

Agents API:

- `GET /api/v1/agents`
- `GET /api/v1/agents/{id}`
- `PATCH /api/v1/agents/{id}` — только Admin
- `PATCH /api/v1/agents/{agent_id}/tools/{tool_id}` — только Admin

## Campaigns

Campaign — маркетинговая инициатива и будущий родитель для стратегии, задач, контента и согласований. В этой итерации Campaign хранит бизнес-контекст, период, автора и полный lifecycle status enum. Поле `strategy` зарезервировано для Marketing Director и недоступно в формах и обычном PATCH.

Поддерживаются статусы `DRAFT`, `PLANNING`, `WAITING_APPROVAL`, `ACTIVE`, `PAUSED`, `COMPLETED` и `ARCHIVED`. Сейчас пользовательский workflow намеренно ограничен: новая Campaign всегда создаётся как `DRAFT`, а единственная доступная lifecycle-операция переводит любое неархивное состояние в `ARCHIVED`. Произвольное изменение status запрещено. Архивирование идемпотентно, архивные записи доступны только для чтения и физически не удаляются.

Список `/campaigns` по умолчанию не показывает архивные записи; фильтр статуса позволяет отдельно выбрать `ARCHIVED` или любой другой status. Список упорядочен по дате создания, затем по UUID.

Campaign API (Admin и Manager):

- `GET /api/v1/campaigns?status=DRAFT`
- `POST /api/v1/campaigns`
- `GET /api/v1/campaigns/{id}`
- `PATCH /api/v1/campaigns/{id}`
- `POST /api/v1/campaigns/{id}/archive`

Проверки Campaigns входят в обычные backend/frontend test suites. Для отдельного backend-прогона используйте `pytest app/tests/test_campaigns.py` после подготовки тестовой PostgreSQL по инструкции ниже.

## Task Workflow

Task — универсальная единица работы внутри Campaign. Задача имеет тип (`CAMPAIGN_PLANNING`, `KNOWLEDGE_RESEARCH`, `WRITE_ARTICLE`, `CREATE_SOCIAL_POSTS`, `CONTENT_REVISION` или `MANUAL`), приоритет, назначенного агента, входные/выходные JSON-данные и lifecycle status.

Статусы: `NEW`, `BLOCKED`, `READY`, `IN_PROGRESS`, `WAITING_REVIEW`, `WAITING_APPROVAL`, `APPROVED`, `COMPLETED`, `FAILED`, `CANCELLED`. Обычная созданная задача сразу становится `READY`, если у неё нет незавершённых зависимостей, иначе — `BLOCKED`. Только `COMPLETED` считается успешным terminal status и разблокирует downstream-задачи; `FAILED`, `CANCELLED` и `APPROVED` не разблокируют их.

Dependencies определяют порядок выполнения и не смешиваются с иерархией `parent_task_id`. Service layer запрещает self-, cross-Campaign и cyclic dependencies. При завершении задачи статусы всех непосредственно зависимых задач пересчитываются в той же транзакции. Удаление последней незавершённой dependency также переводит задачу в `READY`.

Task API:

- `GET/POST /api/v1/tasks`
- `GET/PATCH /api/v1/tasks/{id}`
- `POST /api/v1/tasks/{id}/start`
- `POST /api/v1/tasks/{id}/complete`
- `POST /api/v1/tasks/{id}/cancel`
- `POST /api/v1/tasks/{id}/dependencies`
- `DELETE /api/v1/tasks/{id}/dependencies/{dependency_task_id}`

Manual start/complete endpoints остаются доступны для проверки workflow engine. Для `MANUAL` Task с назначенным активным агентом также доступен реальный фоновый AI-run; остальные TaskType намеренно заблокированы до соответствующих бизнес-итераций.

## Agent Runtime

Backend использует зафиксированный `openai-agents==0.10.5`. SDK выполняет OpenAI-модели через Responses API. HTTP endpoint только валидирует запрос, создаёт `AgentRun` со статусом `QUEUED` и ставит Celery job в Redis; вызов `await Runner.run(...)` выполняется worker-процессом вне HTTP request-response цикла.

Runtime универсален: он загружает из PostgreSQL prompt, model override и enabled tool permissions назначенного агента. Фактическая модель выбирается из `agents.model`, затем из `OPENAI_DEFAULT_MODEL`. System prompt и его SHA-256 сохраняются в каждом AgentRun. Task context передаётся как user input и не дописывается в system prompt.

Lifecycle:

```text
Task READY → AgentRun QUEUED → RUNNING → COMPLETED/FAILED/CANCELLED
                Task IN_PROGRESS → COMPLETED/FAILED/CANCELLED
```

Успешное завершение использует существующий dependency resolver и переводит доступные downstream Tasks из `BLOCKED` в `READY`. Partial unique index PostgreSQL допускает только один активный run (`QUEUED`, `RUNNING`, `WAITING_APPROVAL`) на Task. Повторная Celery delivery идемпотентна. При отмене Task во время model call поздний ответ сохраняется только в AgentRun и не переводит Task обратно в `COMPLETED`.

Ограничения runtime задаются `AGENT_MAX_TURNS`, `AGENT_RUN_TIMEOUT_SECONDS` и `AGENT_MAX_RETRIES`. Retry — явная операция для `FAILED` Task, создающая новый AgentRun без удаления истории. Usage (`request_count`, input/output/total tokens) сохраняется после успешного SDK run; `estimated_cost` пока остаётся `null`.

SDK tracing регулируется `OPENAI_AGENTS_DISABLE_TRACING`. Trace metadata содержит только campaign/task/agent/run identifiers, а передача sensitive inputs/outputs в tracing отключена. Собственные AgentRun и ToolCall остаются бизнес-аудитом приложения. Runtime передаёт модели только пересечение enabled permissions и реально зарегистрированных implementations, поэтому будущие seeded permissions не ломают `MANUAL` run.

Agent Runtime API (Admin и Manager):

- `POST /api/v1/tasks/{id}/run`
- `POST /api/v1/tasks/{id}/retry`
- `GET /api/v1/agent-runs?task_id=...&agent_id=...&campaign_id=...&status=...`
- `GET /api/v1/agent-runs/{id}`

Для ручного live smoke test настройте `OPENAI_API_KEY` и `OPENAI_DEFAULT_MODEL`, создайте `MANUAL` Task с активным Agent и нажмите «Запустить AI». В CI и обычном `pytest` `Runner.run` подменяется; реальные API credits не расходуются.

**Iteration 5 доказывает универсальное AI-выполнение.** Специализированные типы включаются отдельно: CampaignPlan добавлен в Iteration 6, а knowledge search, создание статей и SMM остаются следующими этапами.

## Marketing Director Workflow

Marketing Director стал первым специализированным бизнес-агентом. Для Campaign в статусе `DRAFT` endpoint `POST /api/v1/campaigns/{id}/generate-strategy` атомарно переводит Campaign в `PLANNING`, создаёт `CAMPAIGN_PLANNING` Task, назначает системного агента `marketing_director` и ставит AgentRun в Celery.

SDK Agent использует `output_type=CampaignPlan`. Pydantic и application validators проверяют структуру, разрешённые типы/агентов, уникальность ключей, существование dependencies, отсутствие циклов и обязательную цепочку knowledge → article → social. Валидный результат сохраняется как JSON, увеличивает `strategy_version`, переводит Campaign в `WAITING_APPROVAL` и создаёт `PENDING` Approval со snapshot стратегии. Невалидный или failed run не меняет стратегию и не создаёт Approval.

Согласование поддерживает три операции:

- `POST /api/v1/campaigns/{id}/approve-strategy` — валидирует snapshot, проверяет активность downstream agents, создаёт Tasks/dependencies через TaskService и переводит Campaign в `ACTIVE`;
- `POST /api/v1/campaigns/{id}/request-strategy-revision` — сохраняет feedback, закрывает текущий Approval как `REVISION_REQUESTED` и автоматически запускает следующую planning Task;
- `POST /api/v1/campaigns/{id}/reject-strategy` — сохраняет причину, оставляет snapshot в истории и возвращает Campaign в `DRAFT`.

Approval history доступна через `GET /api/v1/approvals` и `GET /api/v1/approvals/{id}`. Partial unique index запрещает два pending approval одной версии. Row locks и metadata с generated Task IDs обеспечивают идемпотентное согласование без дублирования графа.

Архитектурный принцип workflow:

```text
LLM proposes.
Application validates.
Human approves.
Application executes.
```

Marketing Director не получает executable `create_internal_task`: AI только предлагает CampaignPlan. Бизнес-данные и Task graph изменяет application layer после human approval. Созданные `KNOWLEDGE_RESEARCH`, `WRITE_ARTICLE` и `CREATE_SOCIAL_POSTS` Tasks пока не исполняются AI-runtime — это scope следующих итераций.

## Knowledge Base

База знаний разделена на три бизнес-сущности. `KnowledgeStore` связывает приложение с одним активным OpenAI Vector Store, `KnowledgeSource` описывает происхождение материалов (в MVP — «Ручные загрузки»), а `KnowledgeItem` хранит локальную identity, provenance, внешние IDs и lifecycle документа. PostgreSQL хранит бизнес-метаданные и audit state; исходный файл и retrieval index находятся у OpenAI. Полный текст документов в PostgreSQL не дублируется.

Admin инициализирует Vector Store через `POST /api/v1/knowledge/store/initialize`. Если задан `OPENAI_VECTOR_STORE_ID`, существующий store проверяется и регистрируется; иначе создаётся `iTeam Knowledge Base`. Повторный вызов возвращает текущий active store. Source of truth после bootstrap — `knowledge_stores.external_store_id`.

Upload lifecycle:

```text
UPLOADING → OpenAI File → INDEXING → Vector Store → READY
                                      ↘ FAILED
READY/FAILED → ARCHIVED
```

Поддерживаются `.pdf`, `.docx`, `.txt` и `.md`, размер ограничивает `KNOWLEDGE_MAX_UPLOAD_MB`. HTTP endpoint не ждёт индексацию: worker получает только KnowledgeItem ID, attach выполняется идемпотентно, provider auto chunking остаётся включённым. Таймаут и polling задаются `KNOWLEDGE_INDEX_TIMEOUT_SECONDS` и `KNOWLEDGE_INDEX_POLL_INTERVAL_SECONDS`. Archive удаляет attachment из active Vector Store и исключает документ из retrieval, не удаляя локальный audit record или OpenAI File.
Каждый attach/status вызов также ограничен общим timeout. Потерянный worker обнаруживается задачей `recover_stuck_tasks`: stale `INDEXING` переводится в `FAILED` с кодом `KNOWLEDGE_INDEX_STALE`, после чего Admin может безопасно выполнить retry без создания нового KnowledgeItem.

Knowledge API:

- `GET /api/v1/knowledge/store`, `GET /sources`, `GET /items`, `GET /items/{id}` — Admin и Manager;
- `POST /api/v1/knowledge/store/initialize`, `/upload`, `/items/{id}/retry`, `/items/{id}/archive` — только Admin;
- `POST /api/v1/knowledge/search` — Admin и Manager.

Поиск выполняется напрямую через OpenAI Vector Store Search, без LLM и без SQL LIKE. Каждый provider result сопоставляется с локальным READY KnowledgeItem по OpenAI file ID. Несопоставленные и архивные результаты отбрасываются. Ответ всегда содержит KnowledgeItem/source IDs, source title, filename, OpenAI file ID, excerpt и provider relevance score: provenance обязательна.

`search_knowledge` зарегистрирован как typed Agents SDK FunctionTool. Модели он доступен только при одновременно включённом `agent_tools.search_knowledge` и наличии implementation в registry. Каждый вызов создаёт `ToolCall` (`STARTED → COMPLETED/FAILED`) с аргументами и ограниченным structured result. Для ручного smoke runtime можно назначить `MANUAL` Task Knowledge Keeper; специализированный `KNOWLEDGE_RESEARCH` workflow намеренно остаётся заблокированным до следующей итерации.

Для live smoke задайте `OPENAI_API_KEY`, инициализируйте store, загрузите небольшой MD/TXT через `/knowledge`, дождитесь `READY`, выполните поиск по уникальному marker и затем архивируйте тестовый KnowledgeItem. Автоматические тесты мокируют Files, Vector Stores и Search и не расходуют API credits.

**Knowledge Base и search tool работают независимо от LLM; специализированный workflow описан ниже.**

## Knowledge Keeper Workflow

Knowledge Keeper выполняет `KNOWLEDGE_RESEARCH` через общий Agent Runtime. Запуск разрешён только системному агенту `knowledge_keeper`, если он активен, имеет enabled permission `search_knowledge`, implementation зарегистрирован в Tool Registry и существует active KnowledgeStore. Задача получает Campaign strategy, brief и business context, но не получает содержимое документов напрямую: знания доступны только через tool.

Structured output `KnowledgeResearchResult` содержит query, summary, sufficient flag, gaps и список выбранных `result_key`. Модель не возвращает filename, excerpt, score или локальные UUID источников. Каждый `result_key` детерминированно вычисляется приложением как SHA-256 от локального KnowledgeItem ID, OpenAI file ID и точного excerpt.

Архитектурный инвариант provenance:

```text
Vector Store Search
→ search_knowledge ToolCall.result
→ LLM выбирает только result_key
→ backend сверяет result_key и READY KnowledgeItem
→ KnowledgePackItem копирует provenance из ToolCall
```

`KnowledgeResearchResultProcessor` требует хотя бы один завершённый `search_knowledge` ToolCall, объединяет результаты всех поисковых вызовов текущего AgentRun и отклоняет неизвестные keys. Перед сохранением он повторно проверяет, что каждый KnowledgeItem остаётся `READY`; архивирование между retrieval и persistence приводит к `INVALID_KNOWLEDGE_SELECTION`, а не к молчаливой подмене результата.

При `sufficient=true` атомарно создаются READY KnowledgePack и KnowledgePackItems, Knowledge Task завершается и существующий dependency resolver переводит Writer Task из `BLOCKED` в `READY`. При `sufficient=false` создаётся исторический INSUFFICIENT pack, AgentRun остаётся `COMPLETED`, но business Task становится `FAILED` с `INSUFFICIENT_KNOWLEDGE`; downstream остаётся заблокированным. После добавления материалов обычный retry создаёт новый AgentRun и новый KnowledgePack, не удаляя историю.

Knowledge Pack API (Admin и Manager):

- `GET /api/v1/knowledge-packs?campaign_id=...&task_id=...&status=READY`
- `GET /api/v1/knowledge-packs/{id}`

Task UI показывает verified summary, gaps и provenance каждого фрагмента: source, filename, relevance score, excerpt и selection reason.

## Environment

Скопируйте `.env.example` в `.env`, замените `JWT_SECRET`, `ADMIN_PASSWORD` и остальные placeholder-значения. Не коммитьте реальные секреты. `OPENAI_API_KEY` передаётся только backend и worker через server-side `.env`; frontend получает только `NEXT_PUBLIC_API_URL`.

## Тестовая база данных

Backend integration tests должны выполняться только против отдельной БД. В CI используется `iteam_test` в отдельном PostgreSQL service container. Локальный пример:

```bash
docker compose exec postgres createdb -U iteam iteam_test
docker run --rm --user root --network iteam-ai-marketing_default \
  -e APP_ENV=test \
  -e DATABASE_URL=postgresql+asyncpg://iteam:iteam@postgres:5432/iteam_test \
  -e TEST_DATABASE_URL=postgresql+asyncpg://iteam:iteam@postgres:5432/iteam_test \
  -e REDIS_URL=redis://redis:6379/15 \
  -e TEST_REDIS_URL=redis://redis:6379/15 \
  -v "$PWD/backend:/workspace" -w /workspace iteam-ai-marketing-backend \
  sh -c 'pip install -r requirements-dev.lock && alembic upgrade head && pytest'
```

The pytest fixture resolves its engine from `TEST_DATABASE_URL` and refuses
runtime or reserved databases such as `iteam` and `postgres` before cleanup
SQL can run. If the variable is omitted, it derives the safe `iteam_test`
database from `DATABASE_URL`; destructive test fixtures never use the runtime
database.

Test startup also refuses Redis DB0 and derives DB15 when `TEST_REDIS_URL` is
not set. Celery uses an in-process memory broker and result backend in test
context, so `.delay()` and `.apply_async()` cannot publish into any Redis
queue. The non-zero Redis URL is retained only for application readiness
checks that explicitly ping Redis.

## Типовые ошибки

- `frontend` ждёт нездоровый `backend`: проверьте `docker compose logs backend`.
- порты 3000/8000 заняты: освободите их или измените port mapping в Compose.
- после изменения dependency lock-файла пересоберите images с `docker compose build --no-cache`.
## Writer Workflow

Writer выполняет только задачи `WRITE_ARTICLE`, назначенные активному агенту `writer`. Он не ищет документы во всей базе знаний: application layer вычисляет READY `KnowledgePack` из upstream research tasks и предоставляет Writer инструмент `read_knowledge_pack` только для этих пакетов. Каждый вызов аудируется, а все `knowledge_pack_item_ids` из `ArticleWritingResult` проверяются по фактическим результатам tool calls.

При достаточных материалах Writer создаёт `ContentItem` типа `ARTICLE`, первую `ContentVersion` и нормализованные `ContentVersionSource`, после чего завершает задачу и разблокирует downstream social task. При `sufficient=false` AgentRun остаётся завершённым, но бизнес-задача получает `INSUFFICIENT_ARTICLE_EVIDENCE`; статья не создаётся. Markdown рендерится детерминированно и показывается frontend без исполнения raw HTML.

## SMM Manager Workflow

SMM Manager выполняет `CREATE_SOCIAL_POSTS` только для активного агента `smm_manager`. Application layer передаёт ему разрешённые immutable версии статей, а агент получает полный текст только через `read_content_version`; поиск по Knowledge Base и инструменты публикации ему недоступны.

Результат валидируется как `SocialPostPackResult`: проверяются количество постов, каналы из стратегии кампании, порядок публикации и ссылки на реальные разделы исходной Article Version. Создаются отдельный `SOCIAL_POST_PACK`, индивидуальные `SOCIAL_POST` ContentItems и `ContentDerivation` к статье. Публикация наружу не выполняется.

Article и Social Post Pack имеют независимые `CONTENT_ITEM` approvals. Согласование проверяет immutable version snapshot, поддерживает approve/reject и для Pack атомарно меняет статусы дочерних постов. Approve не означает публикацию.

## Telegram Publishing (Iteration 15)

Telegram-публикация выполняется только для отдельной `Publication`, которую
пользователь явно согласовал и поставил в очередь. `POST /publications/{id}/publish-now`
только переводит запись в `PUBLISHING` и ставит Celery-задачу; HTTP API не вызывает
Telegram синхронно. Планировщик подбирает только просроченные `SCHEDULED` записи.

Для включения провайдера задайте на backend/worker `TELEGRAM_PUBLISHING_ENABLED=true`,
`TELEGRAM_BOT_TOKEN` и `TELEGRAM_TARGET_CHAT_ID`. Токен не хранится в PostgreSQL,
ActivityLog или API-ответах. Ошибки сети с неоднозначной доставкой переводят запись в
`TELEGRAM_RECONCILIATION_REQUIRED`; автоматический повтор в этом состоянии не выполняется,
чтобы не дублировать сообщение.

## Automatic Task Dispatch and Revisions

После явного `AI_AUTOMATION_ENABLED=true` Celery Beat запускает application `TaskDispatcherService`.
По умолчанию автоматика выключена; `AI_AUTOMATION_CAMPAIGN_IDS` ограничивает её кампаниями.
Порядок безопасного ввода описан в [AI commissioning](docs/ai-queue-commissioning.md).
Dispatcher выбирает READY AI
tasks через PostgreSQL `FOR UPDATE SKIP LOCKED` и ставит единичный AgentRun в
очередь `ai_execution`; control jobs поступают в `ai_orchestration`.
Автоматически выполняются KNOWLEDGE_RESEARCH, WRITE_ARTICLE,
CREATE_SOCIAL_POSTS, CONTENT_REVISION и ANALYZE_PERFORMANCE; ручные задачи и стратегическое планирование остаются
явными human actions.

Для Article и Social Post Pack доступен `request-revision`. Backend фиксирует
immutable target/version и комментарий пользователя, создаёт CONTENT_REVISION;
результат создаёт следующую ContentVersion и новый pending Approval, не изменяя
предыдущие версии. Activity Log хранит ключевые события workflow. Внешняя
публикация не выполняется.

## Runtime Resilience and Operations

Transient agent/provider, timeout и queue errors возвращают задачу в READY до
`AGENT_MAX_RETRIES`; dispatcher передаёт Celery countdown с экспоненциальной
задержкой от `AGENT_RETRY_BACKOFF_SECONDS`. Ошибки provenance, permissions и business
insufficiency не повторяются автоматически. После исчерпания лимита задача
остаётся FAILED и доступна для явного административного retry.

`AGENT_RUN_TIMEOUT_SECONDS`, `AGENT_MAX_TURNS` и
`TASK_STUCK_AFTER_SECONDS` ограничивают выполнение. Для SMM используется более
строгий `SMM_AGENT_MAX_TURNS`; каждый Responses-запрос дополнительно ограничен
`AGENT_PROVIDER_REQUEST_TIMEOUT_SECONDS`, а финальная генерация Social Post Pack —
`SMM_FINAL_PROVIDER_TIMEOUT_SECONDS` (оба значения дополнительно ограничены
остатком общего deadline). `AGENT_PROVIDER_MAX_RETRIES` задаёт явный лимит
повторов SDK (для production рекомендуется `0`). Периодический recovery job
находит stale RUNNING AgentRuns с блокировкой PostgreSQL, завершает их как
`AGENT_STUCK` и сохраняет Activity Log. Поздний результат FAILED, CANCELLED или
stale run не меняет бизнес-данные.

`GET /health` остаётся лёгкой liveness-проверкой; `/health/ready` проверяет
PostgreSQL и Redis. Администратору доступен `/api/v1/system/status` с
агрегатами задач, запусков, stuck tasks, pending approvals и последней
активностью. Секреты и payload провайдера в этот endpoint не попадают.

В production middleware ограничивает login, AI actions и загрузку материалов
по настраиваемым минутным лимитам и возвращает единый `429 RATE_LIMITED`.

## Production readiness

При `APP_ENV=production` startup fail-fast проверяет секреты, database/Redis,
OpenAI model/key, secure cookie и explicit `ALLOWED_HOSTS`. CORS разрешает
только `CORS_ALLOWED_ORIGINS`; backend выставляет security headers и HSTS.
`X-Request-ID` возвращается на success и error, а monitoring hook по умолчанию
пишет безопасный structured log без секретов.

Production migration выполняется отдельным one-shot `alembic upgrade head` до
запуска backend/worker/Beat. Для проверки перед release используйте
`scripts/release_check.sh`, после запуска — `scripts/smoke.sh`. Backup/restore,
TLS/reverse-proxy assumptions и rollback policy описаны в `docs/`.

### Self-registration and account passwords

Self-registration defaults to disabled (`SELF_REGISTRATION_ENABLED=false`).
For local normal operations, explicitly set `SELF_REGISTRATION_ENABLED=true` in
the runtime `.env` and restart the backend when applying the reviewed release.
Registration creates MANAGER accounts and directs the user to login. Production
operators must opt in explicitly. Passwords require 12–128 characters and cannot
be blank. The profile page changes the password and keeps the current session;
other sessions are invalidated. Migration `20261006_0021` backfills existing
users with auth_version 1 without changing their hashes or roles. JWTs issued
before this release require one fresh login.

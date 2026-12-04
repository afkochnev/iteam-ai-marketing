# Website Content Manager Stage A — приёмка

Статус: **LOCAL_CHECKS_PASSED / CI_BROWSER_REVIEW_PENDING**. Реализация выполняется отдельно от выпущенных PR #122–124; рабочая БД, очереди, AI-автоматика и производственный сайт не изменяются. B и C не заявляются реализованными.

## Контракт

Шестой агент наследует общую модель (`model=null`), имеет autonomy 2 и четыре исполняемых read tools. Новый typed intent по умолчанию `BLOCKED`, квота запросов равна нулю. Human consent замораживает exact source/site/settings/model, конечные input/output/tool limits и deadline; общий ledger допускает максимум два запроса на intent, включая tool turns, repair и retries. SDK/HTTP retries отключены. Каждый фактический HTTP payload проверяется перед I/O; неизвестный результат не возвращает резерв.

Подготовка требует действующего согласования точной текущей Writer ARTICLE: version ID, actor/time, title и content hash. Сервер фиксирует source snapshot и отдельный digest. Все четыре SDK reader-а оставляют ToolCall evidence того же scope. Содержательные изменения текста/CTA создают заблокированную задачу Writer; её платный запуск этим consent не разрешён. Exact новая одобренная Writer version создаёт новый Studio version/hash и требует нового согласования.

Metadata содержит обязательные непустые blocks, SEO title/description/excerpt, строгие taxonomy IDs, scoped internal links и exact approved media. SEO templates `%%...%%` не поддерживаются. Только серверный renderer строит HTML. Core UUID не используется в Studio FK; immutable bridge хранит обе независимые identities/hashes. Preview, approval и существующий WP worker повторно проверяют bridge/source/site/media. Поздний отменённый ответ сохраняется как raw evidence и не продвигается в активный результат.

Stage A расширяет существующий WP adapter/worker; не создаёт параллельный write executor. Подтверждение rich publication требует REST readback и проверки публичной HTML-страницы. Declared schema не объявляется проверенной записью; недоступные обязательные поля блокируют публикацию. Веб-метрики остаются `NOT_IMPLEMENTED`, маркетинговый эффект не выводится из технической публикации.

## Изоляция и проверки

- Backend lab `analysis_125_e9feef53c643`: readonly source, PostgreSQL 17.12, Redis 8.12 DB15, внутренняя сеть, без моделей, workers и host ports.
- Изолированный TEST WordPress/API/browser использует отдельную БД и Redis DB1. Платная модель не вызывается; deterministic model replay маркируется отдельно от реального CMS roundtrip.
- Миграция 0046 добавляет пять таблиц и nullable WP media receipts без изменения старых payload/hash/approval. Новая immutable история блокирует downgrade; table locks защищают проверку от параллельной записи receipt.
- Ruff/format/mypy: полный PASS `run-20261203T171243-1f88`, 222 source files.
- Backend service/budget/guard targeted: **63 PASS** `run-20261203T171243-c557`. Покрыты реальные SDK readers, default0, concurrent reservations/HTTP hooks, общий budget retry/repair, source/prompt/model/tool/catalog/actor/deadline drift, cancellation/late raw response, immutable exact bridge и approval, новый Writer rebind, отказ durable-origin bypass при смене type/agent/input, согласованность body/blocks.
- Populated migration regression и downgrade-lock proofs: **3 PASS** в `run-20261203T165914-f700`; полный тот промежуточный запуск содержал 58 PASS и одну позднее исправленную проверку согласования partial proposal. Миграция с тех пор не менялась. Это отдельные прогоны, а не утверждение о едином 66-case запуске.
- Финальная узкая delta сохраняет exact `WCM_TRANSPORT_REJECTED` reason до возможного SDK exception wrapping. **7 PASS** `run-20261203T171645-dd69`, проверены immutable event и allowlist полей; full Ruff/format/mypy222 PASS `run-20261203T171558-b09a`.
- Capability API показывает шесть workflow contracts и четыре WCM reader-а; WCM `legacy_manual_sdk_tools=[]` соответствует запрету обхода typed consent через MANUAL. Финальная совместимость API/RBAC/seed проверяется отдельно перед full suite.
- Полный локальный backend suite `run-20261203T172657-434c`: **1921 PASS, 1 SKIP, 2 compatibility failures**. Проверка началась до последних узких исправлений. Два отказа — устаревший seed count и legacy WordPress read-selector; сохранены исходные доказательства этого запуска, он не объявляется полным PASS финального дерева.
- После исправлений: **34 PASS** WP regressions `run-20261203T174255-294f`; **3 PASS** seed compatibility + FAILED/CANCELLED status projection `run-20261203T174510-b651`; final Ruff/format/mypy **PASS**, 222 source files, `run-20261203T174423-deaa`. Projection не меняет ledger, старый intent или право retry. Финальное дерево должно пройти полный CI; второй одинаковый локальный suite не повторялся.

Финальные backend/CI/browser результаты, независимый review и manifest источников заполняются после фактического завершения. Производственная миграция, развёртывание, реальные публикации и платные запросы остаются отдельными решениями владельца.

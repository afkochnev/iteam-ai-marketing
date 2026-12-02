# Финальная проверка durable authorization PR #109 — 2 декабря 2026

Финальный review выявил два блокирующих дефекта при вводе общих AI-исполнителей. Обычный PATCH готовой задачи после создания QUEUED AgentRun мог смешать назначение/tools нового агента с prompt/model/context прежнего запуска. Отдельный Publication Planner мог исполнить отменённую задачу и сохранить поздний результат, заменив CANCELLED на COMPLETED. Для воспроизведения не нужны подмена broker сообщений или реальная модель.

## Исправление

Generic claim повторно проверяет связь Task/AgentRun/Agent/campaign, ACTIVE агента, уже архивированную кампанию и замороженную команду до RUNNING. Новые запуски фиксируют тип, title/description, input_data, requires_approval и исполняемые tools. Выданные после постановки права не расширяют запуск; отозванные tools исключаются. Недействительное разрешение завершается AGENT_CLAIM_INVALID с единственным audit event, без обращения к модели. Неверная generic-доставка analyst/planner сохраняет QUEUED запуск для правильного исполнителя.

Claim и enqueue используют порядок Task → AgentRun → Agent. Редактирование задачи, её зависимостей и отмена перечитывают состояние под Task lock; изменения агента/tools сериализуются на Agent row. Recovery не ждёт занятые Task/AgentRun: обе строки выбираются SKIP LOCKED до enqueue. Это сохраняет совместимость с отдельным SMM adapter, который готовит работу под Task → AgentRun.

Planner сохраняет application-owned authorization snapshot, проверяет Task/Run/Plan/ACTIVE Director и frozen command до первого вызова модели, перед каждой repair-попыткой, после ответа и перед коммитом. Результат отменённой или изменённой команды не создаёт plan items и не заменяет CANCELLED/REJECTED. Enqueue перечитывает Plan под lock и не отправляет отозванную команду; failure path также сохраняет отмену. Уже отправленный provider request может завершиться после отмены, но его результат и последующая repair-попытка не принимаются.

## Совместимость и границы

Схема остаётся `20261128_0041`, HTTP API и поля ответов не меняются. Старый/новый frontend используют прежние контракты. Старые generic/SMM runs без новых JSON snapshots сохраняют прежний current-tools контракт с новыми identity/ACTIVE/campaign проверками. Старый planner run без доказательства authorization завершается fail-closed при доставке; это отдельная проверенная политика, а не разрешение на replay.

Исторические `ai`, `ai_control`, `ai_live_test`, `metrics` не потребляются и не мигрируют. Producer/worker release должен переключаться согласованно. Master flag и campaign allowlist не отзывают уже начатое исполнение. Проверка ARCHIVED относится к queue-to-claim; эта доработка не вводит общий lifecycle ретроактивного отзыва всех RUNNING работ и не решает продуктовую freshness KPI/strategy/knowledge.

## Проверки

Добавлены `test_agent_claim_authorization.py` и `test_publication_plan_authorization.py`: обычные API изменения/отмена, ACTIVE/ARCHIVED, frozen tools/intent, late response/repair/commit, legacy policy, неверная specialized доставка, idempotence и реальная PostgreSQL конкуренция. Lock-order/recovery tests используют события SQL и NOWAIT, без sleeps и без реального broker/provider.

Изолированный focused backend: **148 PASS**, включая все **44** новые регрессии, routing/commissioning и SMM. Mypy: **206 рабочих модулей PASS**; Ruff/format PASS. Использованы новые отдельные PostgreSQL/Redis, read-only source mount, без production credentials/сети. Полный Linux backend, Compose/shell contracts и остальные gates точного commit проверяются в PR CI. Локальный полный прогон и ограничения Windows/dev-image harness сохранены без подмены PASS в `ai-release-review-20261202/`. Принятый реальный цикл аналитики/эксперимента/медиаплана от 1 декабря не повторялся: исправление проверяет authorization, не меняет модельный аналитический контекст.

Это не рабочее развёртывание. Подписанные post-merge образы, Windows-профиль, exact-image rehearsal и конкретный пакет рабочего переключения остаются отдельными этапами после согласования merge.

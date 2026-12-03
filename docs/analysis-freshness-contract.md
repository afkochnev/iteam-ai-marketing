# Актуальность анализа: продуктовый контракт v1 (#112)

## Расширение #114: формальная оценка экспериментов

Interpretation contract `marketing-analysis-context-v3-experiment-evaluation`
замораживает все immutable версии плана оценки, точное согласование и baseline,
а также формальный результат, включая планы DRAFT. Их изменение даёт причину
`EXPERIMENTS_CHANGED`. Предыдущие контракты получают UNKNOWN без backfill и
автоматического обращения к модели. Исторические отчёты, согласования,
evidence identity и gates явного согласия на расходы сохраняются.
Подробности: [контракт оценки экспериментов](experiment-evaluation-contract.md).

## Приёмка и границы

Выпуск #113 сохраняет canonical context algorithm v1 и evidence identity, добавляет замороженный `claim_catalog` version/digest и повышает interpretation contract до `marketing-analysis-context-v2-structured-claims`. Старый interpretation contract получает UNKNOWN без backfill; подробности в [контракте проверяемых утверждений](analysis-claim-verification-contract.md). Сама смена контракта не запускает модель и не меняет историческое review.

Версия реализует машинное сравнение структурированных входов, а не проверку истинности произвольного текста. Read-only freshness никогда не вызывает модель, не создаёт задачи и не меняет историческое решение владельца. Старые отчёты, ACCEPTED/REJECTED, AgentRun и provenance сохраняются без backfill.

## Два независимых идентификатора

`evidence_fingerprint` сохраняет прежнюю функцию: campaign ID + множества immutable metric snapshot IDs, feedback IDs и completed experiment IDs. Цель, стратегия, KPI и знания в этот fingerprint не входят. Порядок и повторы ID несущественны.

`analysis_context_digest` — SHA-256 canonical JSON контракта версии 1: campaign ID; semantic goal; strategy и strategy_version; все определения KPI (ID, metric, target, comparison, channel, период, active); точные ссылки на знания и SHA-256 полного исходного содержимого/выдержки, доступность источника/пакета/документа, file IDs; ID и SHA-256 полного текста опубликованных content versions; версия правил интерпретации. Цель/строки стратегии нормализуются по Unicode NFC и layout whitespace, словари canonical-key-sorted, множества KPI/knowledge/content sorted; порядок массивов внутри стратегии сохраняется. Decimal target нормализуется точно, NULL остаётся отличным от 0. Transport timestamps, secret metadata, decorative campaign name и UI-поля не участвуют.

Knowledge scope — источники, непосредственно связанные с опубликованными версиями или их точной исходной статьёй. Новые несвязанные библиотечные документы не считаются использованным контекстом отчёта. Статус, полное содержимое и excerpt digest всех связанных inputs замораживаются; модели передаётся существующий ограниченный набор выдержек. Изменение использованного источника за границами обрезанной выдержки также меняет digest. Ни поиск у провайдера, ни новый research не выполняются.

Сравнивается сохранённое локальное состояние источника. Изменения внешнего файла до его синхронизации не наблюдаются; если полное содержимое локально отсутствует, фиксируются file ID, доступность и digest фактически сохранённой выдержки, без вымышленного полного content hash.

`input_snapshot` содержит точные JSON-значения фактов, серверных KPI evaluations, ID и версии входов, context payload/version/digest. `input_snapshot_digest` фиксирует весь снимок. Retry исполняет тот же снимок; ни текущие данные, ни mutable ORM references его не подменяют. Для новых versioned строк БД отклоняет UPDATE identity, input snapshot, task/parent link и strategy version. Аудит дополнительно хранит оба digest и parent ID.

## Состояния и причины

GET list/detail и ответы команд добавляют read-only `freshness` со временем проверки, текущими digest, reason codes и возможностью повторного анализа:

| Состояние | Значение |
| --- | --- |
| CURRENT | Контекст v1 и набор доказательств совпадают с замороженными входами |
| CONTEXT_CHANGED | Изменились goal/strategy/KPI/knowledge/content inputs |
| NEW_EVIDENCE | Изменились metric/feedback/completed experiment IDs или замороженные результаты эксперимента |
| UNKNOWN | Legacy без digest, несовместимая версия контракта или нарушенная целостность снимка |

Причины: GOAL_CHANGED, STRATEGY_CHANGED, KPI_CHANGED, KNOWLEDGE_CHANGED, CONTENT_CHANGED, METRICS_CHANGED, FEEDBACK_CHANGED, EXPERIMENTS_CHANGED, CONTRACT_CHANGED, LEGACY_CONTEXT_UNKNOWN, SNAPSHOT_INTEGRITY_UNKNOWN. Если есть изменения и контекста и доказательств, сохраняются все причины, статус NEW_EVIDENCE. CURRENT — сравнение входов на checked_at, не обещание будущей актуальности или качества выводов.

Review остаётся историческим решением по снимку: ACCEPTED не объявляет отчёт вечно актуальным, не выполняет действие и не разрешает публикацию. Создание новой гипотезы с source analysis, использование accepted snapshot и новое применение optimization action требуют CURRENT. Legacy UNKNOWN требует новой явной интерпретации. Идемпотентный просмотр уже применённого артефакта сохраняется. Существующие version/approval/allowlist/RBAC/cancellation gates продолжают действовать.

## Контролируемый повторный анализ

POST `/feedback-analysis/{id}/reanalyze` (alias `/performance-analysis/{id}/reanalyze`) требует `confirm_reanalysis:true`, `expected_context_digest` и `expected_evidence_fingerprint`, полученные из freshness. При конкурентной смене входов сервер отвечает ANALYSIS_CONTEXT_CHANGED; клиент обновляет данные и запрашивает новое подтверждение.

Сервер сериализует подготовку по campaign row lock. Новая строка имеет parent_analysis_id, новый snapshot и отдельные будущие review/AgentRun; исходная строка не меняется. DB unique key `(campaign_id,evidence_fingerprint,analysis_context_digest)` дедуплицирует одинаковые интерпретации. Legacy сохраняет отдельную прежнюю uniqueness при NULL context digest. Повтор того же запроса возвращает ту же строку/Task даже во время cooldown. Для новой интерпретации действуют campaign-wide cooldown `optimization_analysis_cooldown_hours` и запрет параллельной незавершённой DRAFT-задачи. Сформированный DRAFT, ожидающий review, не является выполняющейся задачей. Старый DRAFT можно сохранить без согласования и запросить новую интерпретацию после cooldown.

Обычный generate и автоматический discovery при тех же evidence IDs возвращают прежнюю запись: context-only change не запускает платную модель и не создаёт автоматическую новую интерпретацию. Discovery новых доказательств сохраняет cooldown/active gates. Ручная подготовка нового набора evidence сохраняет прежний контракт; новый endpoint reanalyze всегда соблюдает cooldown.

По умолчанию команда создаёт BLOCKED Task без права платного вызова. Для явного согласования расходов тот же инициатор ADMIN/MANAGER передаёт `authorize_model_requests:true,max_model_requests:2`; UI явно сообщает о потенциальной оплате основного запроса и одного repair. Инициатор может разрешить свой уже подготовленный BLOCKED отчёт повторением reanalyze с теми же expected digest. Согласие связано с immutable analysis ID/snapshot и записано в PostgreSQL: actor, время, лимит2 и использованные запросы. Worker проверяет согласие и активность actor перед исполнением, резервирует запрос в БД до external I/O. Общий лимит2 распространяется на все retry/runs; повтор согласия не пополняет бюджет, а БД отклоняет его уменьшение/сброс. Generic Task status/input update не заменяет согласие. Отмена задачи продолжает действовать перед каждым запросом и финальной записью.

Freshness и context-only discovery дают 0 model calls. Существующий контракт первоначальных manual/evidence-driven анализов не расширяется; AI automation, campaign allowlist и режимы scheduler остаются под существующим управлением. В этой разработке provider calls — offline stubs; реальные запросы, рабочие миграции и deployment требуют отдельного согласования владельца.

Дополнительные входы контекста: состав publication IDs/channel/published_at и серверные KPI calculations/coverage. Они обнаруживают повторное размещение той же версии без новых метрик. Decimal canonicalization использует точный coefficient/exponent без округления Decimal context, включая значения длиннее 28 цифр. Причины дополнены PUBLICATIONS_CHANGED, CALCULATION_INPUTS_CHANGED, EVIDENCE_VALUES_CHANGED. CANCELLED/FAILED/COMPLETED задачи не блокируют новую интерпретацию; cooldown сохраняется.

## Миграция 0043 и сохранность

0043 добавляет nullable context/consent columns, parent FK, счётчик использованных запросов с default0 и отдельный индекс контекстной интерпретации. Никаких UPDATE старых значений, пересчёта fingerprint или удаления истории. Legacy-only downgrade сохраняет все прежние поля. Обратная миграция отказывается выполняться при любой versioned interpretation/cost consent: она не удаляет отчёты и не сбрасывает согласованный бюджет ради старой схемы. Рабочая миграция и развёртывание требуют отдельного согласования владельца.

Критерии приёмки: изменение каждой из шести категорий входов объясняется reason code; порядок KPI/IDs/словарей и whitespace цели не создают ложную stale; exact old snapshot/fingerprint/approval/provenance неизменны после reanalysis; конкурентные запросы дедуплицируются; cooldown/active gate и stale source/apply gates проверяются; legacy UNKNOWN отображается честно; read-only freshness и context-only discovery дают 0 model calls; новый run не получает разрешение parent.

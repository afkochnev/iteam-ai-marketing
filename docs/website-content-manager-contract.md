# Website Content Manager: продуктовый контракт v1

Статус: **A — IMPLEMENTATION / ACCEPTANCE_PENDING; B — DESIGN; C — NOT_IMPLEMENTED**. Владелец отдельно разрешил параллельную реализацию A 03.12.2026 в ветке `codex/website-content-manager-stage-a`. Исходный проектный пакет и PR #122–124 сохраняются отдельно. Код и тестовая приёмка не добавляют агента в рабочую БД и не разрешают платную модель или производственную публикацию. Рабочие миграции и развёртывание требуют отдельного согласования.

## Идентичность и ответственность

| Поле | Контракт |
| --- | --- |
| Name | Website Content Manager |
| Slug / role | `website_content_manager` / `website_content_manager` |
| Русское название | Менеджер контента сайта |
| Autonomy | 2; не заменяет серверные согласования |
| Model | `Agent.model=null` наследует общую модель проекта; ADMIN может выбрать override; фактическая модель замораживается в AgentRun |
| Сайт | WordPress `https://blog.iteam.ru`, только явно разрешённый server target |

Marketing Director определяет стратегию и задачи; Knowledge Keeper поставляет проверенные источники; Writer отвечает за экспертное содержание; Website Content Manager (WCM) предлагает подготовку и оптимизацию для сайта; существующий WordPress Worker выполняет техническую запись; Marketing Analyst оценивает результат; человек принимает существенные решения. WCM не получает полномочия Writer/Director/Analyst или CMS worker из названия роли.

## Этапы и dependency gate

**A — подготовка и согласованное размещение.** Шестая карточка, конфигурация, задача подготовки утверждённой статьи, metadata/SEO/оформление/иллюстрации/перелинковка/CTA, preview, точное согласование, WordPress draft и публикация через существующий worker, readback опубликованной страницы на тестовом сайте. Отсутствие веб-метрик не блокирует A. Контракт/Issue — подготовительная работа A; они не означают, что весь A реализован.

**B — аудит и актуализация.** Инвентаризация существующих материалов, устаревание, broken links/оформление, тематические пробелы и дублирование, предложения обновления. Каждое обновление имеет версию, diff, согласование, журнал и разрешённое восстановление. Неуправляемые старые WP-страницы сначала получают проверенную source mapping; URL сам по себе не даёт разрешения изменять страницу.

**C — оптимизация по реальным метрикам.** Зависит от [#116](https://github.com/afkochnev/iteam-ai-marketing/issues/116). Используются реальные observations с publication/version/period/source/observed_at/coverage; NULL отличается от нуля. WCM использует принятые и актуальные рекомендации Analyst, предлагает задачи обновления и протокол оценки. Ни техническая публикация, ни SEO-поля не доказывают маркетинговый эффект. Неполные данные дают `INSUFFICIENT_DATA`; трафик/конверсии/search impressions не выдумываются. Социальный метод экспериментов #114 нельзя автоматически объявлять подходящим для любых веб-метрик: метод и единицы требуется определить явно.

## Точки текущей архитектуры

Аудит выполнен по main `1b824db66a1905cef9d7bf1feafe2b5cad7e2918` и проверенному дереву PR124 `ee4cf27bf5eb16bb32ce3c0d7260b26a167ce43f`.

- `backend/app/models/agent.py`: slug/role в БД — VARCHAR, Python `AgentSlug`/`AgentRole` перечисляют пять ролей. Добавить constants, seed и prompt; существующие пользовательские настройки seed не перезаписывает.
- `AgentRunService` уже разрешает `agent.model or OPENAI_DEFAULT_MODEL` и замораживает контекст/модель. `autonomy_level=2` и `AgentTool.requires_approval` — не новые execution gates.
- `models/task.py`, `schemas/agent_outputs.py`, `agents/output_registry.py`, `services/task_result_processors.py`: отдельный typed сценарий `PREPARE_WEBSITE_CONTENT`, PostgreSQL TaskType migration, claim, output validation и result processor. Не добавлять новый тип в автоматический dispatch до отдельной политики допуска.
- `agents/tool_registry.py` — единый capability registry PR120; карточки/API отражают исполняемые функции, а не произвольные строки AgentTool. Сейчас реальных SDK-функций три. Новые функции должны иметь реальный handler, scoped context и регрессии.
- Writer использует core `ContentVersion`; Studio/Website/WordPress используют **другую** семью `ContentAssetVersion` / `ContentAssetApproval`. `ArticleDraft.source_version_id` указывает на Studio version. Передача UUID core-версии в этот FK запрещена.
- Существующие Studio, website package, WordPress execution/worker/claim/revision механизмы сохраняются. Нового параллельного WP клиента, worker или approval engine не создаётся.

## Точная исходная версия и Studio bridge

1. Сервер выбирает разрешённую ARTICLE-версию Writer в той же кампании/workspace и фиксирует version ID/number, immutable snapshot hash и точное действующее content approval. Один reader allowlist не доказывает согласование.
2. При постановке, durable claim, сохранении результата и согласовании сервер повторно проверяет scope/approval/hash. При смене или отзыве согласованного источника выдаётся conflict; модель не подменяет источник текущей версией.
3. Новый минимальный immutable bridge связывает core ContentVersion с созданной Studio ContentAssetVersion: оба ID, оба hash, source approval, AgentRun/Task, actor, время и provenance. FK семейств различны и проверяются сервером. Идемпотентность по run/result не создаёт дублирующих asset versions.
4. Представление подготовки и его approval используют существующие Studio версии/ContentAssetApproval. Согласование core статьи не переносится автоматически на другой hash/семью артефактов. В UI показываются обе версии и diff.
5. Подготовка заголовков, SEO-полей, excerpt, formatting, illustrations/alt/captions, внутренних ссылок и CTA сохраняется как новая версия предложения. Исходная утверждённая статья никогда не обновляется in-place.
6. Изменение экспертного текста, видимого смысла заголовка или добавление содержательного CTA отмечается `SUBSTANTIVE_PROPOSED`, создаёт отдельную content revision/Writer task и требует согласования новой версии. До этого соответствующая версия не допускается к CMS execution. Сервер проверяет фактический diff: слова модели `PRESENTATION_ONLY` не разрешают изменённый видимый текст. Старое prepared proposal помечается superseded/непригодным для execution без удаления истории. Изменения должны содержаться в **точной новой утверждённой Writer-версии**; затем создаются новый bridge, prepared version/hash и отдельное согласование этого предложения. Approval другой/несвязанной Writer-версии не разблокирует старый Studio hash. Переподготовка не вызывает модель автоматически и требует собственного доступного разрешения расходов. Алгоритм сравнения текстов не доказывает сохранение смысла; финальная проверка человеком обязательна.
7. Чистое оформление также имеет отдельный подготовленный hash, sanitized preview и согласование. Сервер использует ограниченный renderer/sanitizer; модель не поставляет исполняемые scripts, произвольные CMS запросы или доверенный HTML без валидации.

## Structured result

Предлагаемое имя — `WebsiteContentPreparationResult`, `schema_version=1`, строгая схема `extra=forbid`. Это контракт будущей реализации, не уже доступный SDK output.

```text
source_ref:
  content_item_id, content_version_id, version_number,
  approval_id, source_snapshot_hash
site_ref:
  server_target_id, capability_snapshot_id
sufficient: boolean
article_proposal | null:
  title, seo_title, meta_description, excerpt, slug_suggestion
  formatting, taxonomy_suggestions[], media_suggestions[]
  internal_links[], cta
placement_proposal | null:
  server_target_id, suggested_at_utc | null, display_timezone, reason
source_refs[]:
  proposal_path, source_version_id, source_section_key / source_id
content_change:
  classification: PRESENTATION_ONLY | SUBSTANTIVE_PROPOSED
  change_summary[], requires_writer_revision
gaps[], warnings[], limitations[]
```

Каждый taxonomy/media/internal-link suggestion содержит ID/URL из разрешённого site/source catalog и его source reference. Media ссылаются на разрешённые asset versions/file hashes, имеют alt/caption и проверяемые сведения о происхождении; лицензия не придумывается. Новое создание изображения, если потребуется, проходит существующий creative workflow и отдельное разрешение расходов.

Expected source/site IDs и hashes назначает сервер; повторённые моделью значения сравниваются с ними. Предложенное время — timezone-aware UTC с явно выбранной зоной отображения; сервер проверяет допустимость и ожидает human execution approval. Оно не создаёт scheduling job. Сервер рассчитывает canonical preparation hash, сохраняет исходный ответ/ошибки в existing AgentRun evidence, связывает результат с фактическими успешными read ToolCalls и не доверяет model-supplied support flags или publication status. При `sufficient=false` proposal отсутствует и обязательны gaps. Free prose требует проверки человеком; модель не может доказать смысловую или фактическую истинность произвольного текста.

На сервере к каждому полю добавляется support state: `DECLARED_BY_SITE`, `VERIFIED_ON_TEST_SITE`, `PROPOSAL_ONLY`, `UNVERIFIED` или `UNSUPPORTED` с причиной и capability source. Только проверенные worker-поля включаются в write payload. Неподдерживаемые предложения видны владельцу, не отбрасываются молча и не объявляются записанными.

## Минимальный инструментарий

| Чтение | Реализация и граница |
| --- | --- |
| Утверждённая статья | Расширить существующий `read_content_version` scoped scenario WCM; серверный workflow дополнительно проверяет approval/hash/campaign/workspace |
| Метаданные сайта | Новый исполняемый read handler возвращает frozen capability/taxonomy/media/template catalog конкретного allowlisted target; никаких credentials, конфигурации сервера целиком или приватных plugin settings |
| Внутренние страницы | Новый scoped search по доступному подтверждённому index/API страницам сайта; IDs, canonical URL, title/excerpt, revision/source/observed_at; bounded results, без произвольного URL fetch/SSRF |
| Факты размещений | Read handler существующих Studio/Publication/WordPress receipts: target/post ID, version/hash, canonical URL, confirmed status/time; предложенное размещение не становится подтверждённым |
| Веб-метрики | Этап C: reader адаптера #116 с permissions/period/units/coverage/provenance. До реализации #116 capability явно недоступна/NOT_IMPLEMENTED; отсутствие данных не подменяется stub-числами и не блокирует A |

Handlers проверяют runtime actor, task/run, workspace/campaign, exact ID allowlist, active status, frozen enabled-tools set и read-only target. Capability registry, task freeze и runner используют один и тот же registered handler set. Admin-only настройки prompt/model/tools; выключенный/неподдерживаемый инструмент реально недоступен модели. Prompt injection из статьи/сайта не расширяет scope.

Модель не получает WP write credentials, произвольный SQL, REST publication API, publish/update/restore tool или произвольные HTTP calls. У AI executor нет WP write secrets; worker получает их отдельно. Сетевой read adapter работает на сервере и возвращает только разрешённую проекцию. Название `requires_approval` в legacy-настройке не изображается полноценным consent gate.

## Разрешение запуска, лимиты и отмена

Это обязательное расширение WCM workflow, **пока не реализованное** общим generic runner. Existing `max_turns` и proposed ADR011 не являются общей durable модельной квотой. Можно переиспользовать проверенный подход #112, но его analysis-specific поля нельзя объявлять уже действующей WCM authorization.

- Подготовка задачи по умолчанию не разрешает paid execution: `model_request_limit=0`, BLOCKED до явного действующего human consent. GET/preview/status, шестая карточка, новый prompt и autonomy2 не запускают модель. Gate применяется ко всем запускам роли WCM, включая generic MANUAL, typed сценарий, retry и repair; смена TaskType не обходит authorization.
- Server authorization фиксирует actor/time, task/root budget ID, точные source/approval/site/capability/settings hashes, фактически разрешённую model, конечные `model_request_limit` (не более2), `max_input_tokens`, `max_output_tokens`, `max_tool_calls`, retry/repair limit и deadline. Нулевые/отсутствующие лимиты или неразрешённая/отсутствующая общая модель блокируют вызов. UI показывает scope и ограниченность расходов до consent; изменение модели/источника/scope требует нового решения.
- **Перед каждым** model request/turn/transport attempt сервер атомарно проверяет consent, source, cancel/deadline и остаток квоты, затем durable резервирует запрос до сетевого I/O. SDK retry отключён либо каждую попытку перехватывает тот же pre-I/O gate; reserve один раз на AgentRun недостаточен. Tool calls имеют отдельный замороженный конечный лимит и scope.
- Retry, repair, resume и новые AgentRun одного root intent делят один ledger; счётчик не сбрасывается. Timeout с неизвестным биллингом не возвращает резерв автоматически. Дублированная постановка/claim идемпотентна по root intent и frozen input digest, не создаёт второе платное выполнение.
- Cancellation/отзыв/истечение срока проверяются до каждого I/O и после ответа. Поздний ответ сохраняет raw response, attempts/cost/причину отказа, но не становится активным prepared result, не получает approval и не создаёт successor CMS execution. Ни retry, ни refresh страницы не обходят отмену.
- Исходные ответы и причины отклонения сохраняются по подходу #113 без HTTP headers/credentials и без скрытой semantic validation-модели. Paid image generation и другие оплачиваемые сервисы требуют отдельного bounded consent и не включаются незаметно в WCM tools.

Регрессии: конкурирующая постановка/резервирование, per-turn/SDK retries, repair без budget reset, deadline/cancel до и во время request, late-result nonpromotion/raw-cost preservation, отсутствующая общая модель, GET без model calls и отсутствие обхода gates через MANUAL/TaskType/tool/config/prompt.

## WordPress support и внешние действия

Исходный production adapter не реализовывал SEO title/meta description/excerpt/categories/tags/caption roundtrip. Реализация A расширяет тот же adapter и worker; фактическое исходное read-only исследование сайта и ограничения сохранены в [матрице поддержки](website-content-manager-site-support.md). Public OPTIONS/POST schema не доказывает authenticated write permission, сохранение meta или отражение SEO в HTML. SEO title и description — непустой обычный текст, Yoast-шаблоны `%%...%%` не поддерживаются.

Этап A расширяет **существующий** adapter только для реально поддержанных полей. Для Yoast meta требуется проверка конкретных зарегистрированных полей, прав и render/readback на изолированном тестовом WordPress. Полный A DONE требует roundtrip всех обязательных полей. Если SEO-поля нельзя сохранять безопасно, они остаются предложениями с явным manual/unavailable статусом и готовность A обозначается PARTIAL. Только отдельное документированное решение владельца об изменении scope позволяет принять ограниченный вариант; такое решение не делает неподдерживаемую запись реализованной.

Последовательность:

1. Утверждённая статья → подготовка WCM → immutable Studio proposal/version + exact source bridge.
2. Человек смотрит metadata, ссылки, media, formatting preview и текстовый diff. Содержательная правка требует новой версии Writer и отдельного approval.
3. Человек согласует exact prepared version/hash. Отдельный existing execution approval связывает operation, target, version/hash, schedule и actor.
4. Создание **внешнего WP draft тоже является записью** и требует разрешённого серверного workflow. Предложенное время не планирует публикацию автоматически. Scheduling/publish идут через существующий WordPress Worker и его gates.
5. Worker повторно проверяет active target, source/approval/prepared hash, execution intent, claim/cancel и capability snapshot. Только затем выполняет утверждённую операцию.
6. Receipt подтверждается GET/readback: фактические post ID/URL/status/body, metadata/taxonomies/media/alt в пределах declared support, exact version mapping. HTTP200 сам по себе не означает CONFIRMED. Неожиданное нормализованное содержимое, slug collision или drift → NEEDS_REVIEW/conflict, не ложный успех.

Идемпотентность охватывает Task/AgentRun/result/bridge/execution intent и worker retries. Timeout после успешного remote write приводит сначала к reconciliation по подтверждённому idempotency/receipt, а не слепому повторному POST. Cancellation/утрата approval до записи блокирует операцию. Ошибка WP хранит redacted причину и сохраняет старую рабочую версию. Update/restore не удаляют историю и требуют новых version/action approvals. Изменение permalink уже опубликованной статьи — отдельная существенная операция; текущий запрет смены slug нельзя незаметно отменить.

## Studio и интерфейс

- Шестая карточка Agents с русским названием, назначением, autonomy2, реальными capability statuses и model inheritance/override.
- ADMIN настройки model/prompt/tools; другие роли получают разрешённое чтение/задачи/согласования по existing RBAC.
- Typed задачи подготовки статьи с exact source/approval и состоянием готовности, стоимости/разрешения запуска, cancellation и ошибками.
- Studio — основной маршрут для SEO metadata, category/tag/media proposals, внутренних ссылок, formatting preview, source diff, согласования и истории решений.
- В одном месте видны core source version, Studio prepared version, approval subject/hash, execution approval и подтверждённый WP receipt. Draft/scheduled/failed/confirmed не смешиваются.
- Старая история совместима. Наличие шестой карточки не означает готовность credentials/runtime/CMS. Старый frontend/new backend и наоборот показывают неподтверждённые возможности честно.

## Критерии приёмки и доказательства

1. Регистрация шестого агента, safe seed, inheritance/override и ADMIN RBAC; runtime не получает новые write powers/автозапуски по autonomy2.
2. Реальные четыре read-инструмента A в registry/runner/UI; scope, disabled tools и prompt injection не обходят контекст. Reader C зависит от #116, без fake metrics.
3. Exact approved core source → immutable typed Studio bridge → structured preparation → отдельный review: stale source/hash, чужая кампания/роль, отсутствие approval и substantial edits блокируются.
4. Metadata/SEO/formatting/taxonomy/media/alt/captions/internal links/CTA видны в Studio; неподдерживаемые поля имеют явный статус; preview безопасен.
5. В изоляции **реальный тестовый WordPress**: approved article → WCM preparation → SEO/formatting → human approval → existing Worker → подтверждённая TESTSITE publication. Fake HTTP/model providers допустимы для регрессий, но не заменяют реальный CMS roundtrip. Платная реальная модель для приёмки не обязательна и без consent не вызывается.
6. Тесты version/approval/target/schedule drift, unrelated Writer approval/old prepared hash rejection, duplicate submit/retry/timeout-after-write, durable model/tool budgets, cancel/revocation/deadline/late responses, missing credentials/model, WP403/429/5xx/invalid response, link/media failures, raw response sanitization и сохранности старой версии/истории.
7. Изолированные PostgreSQL/Redis/migrations, backend regressions, frontend tests/types/lint/build, Playwright full journey, CI, независимый review и immutable evidence; утверждённая версия и рабочие очереди не изменяются.
8. Этап B доказывает inventory/source mapping, понятные причины устаревания, updates/restores с approvals и историей; не выполняет массовый rewrite.
9. Этап C принимается после #116 с реальными source IDs/period/NULL/coverage, актуальными принятыми Analyst recommendations и воспроизводимой оценкой достаточности. Наличие страниц/SEO score не выдаётся за трафик или конверсию.

Issue и основной план должны отдельно показывать готовность A/B/C, integration gate122–124, capability gaps и оставшиеся owner approvals. Новый код и его evidence не добавляются в PR122–124 или их запечатанные пакеты.

## Реализованный серверный протокол A

`GET/POST /campaigns/{id}/website-preparations` читает историю и создаёт `BLOCKED` intent с нулевой квотой; `POST /campaigns/{id}/website-site-snapshots/capture` читает только настроенный серверный target. Снимки сайта неизменяемы, публичный HTTP payload не принимает support flags от модели или пользователя. Подготовка фиксирует approved Writer source, actor/time, title/body/CTA, site/catalog/media/placements, настройки и отдельный `input_digest`.

`POST /website-preparations/{id}/authorize` требует точные digest/model, явное согласие на возможную оплату, от одного до двух запросов, input/output/tool limits и deadline не более 24 часов. `max_input_tokens` является консервативным пределом **UTF-8 байтов фактического JSON-запроса**, включая SDK schemas/history; он ограничен 131072. Output limit передаётся SDK и проверяется непосредственно перед HTTP I/O. Транспорт не делает retries/redirects; каждый ordinal может отправиться только один раз. Неизвестный результат сохраняет использованный резерв. Создание или чтение intent не вызывает модель.

Все четыре reader-а исполняются через SDK и оставляют scope/input-digest ToolCall evidence. Source read ограничен одной точной Writer version; поиск ограничен десятью страницами замороженного публичного каталога. Template selection и веб-метрики пока недоступны; не добавляются как фиктивные исполняемые инструменты. Свободный текст модели не получает автоматического доказательства истинности.

Текст rendered blocks обязан совпадать с canonical `article_proposal.body` с точностью до пробельного оформления. Противоречащие друг другу body/blocks отклоняются с `WCM_INCONSISTENT_PREPARED_BODY`, сохраняя исходный ответ и причину; двусмысленная задача Writer не создаётся. Изменение согласованного текста/заголовка/CTA классифицируется отдельно от изменения heading/list/paragraph представления.

В PostgreSQL сохраняются append-only site snapshots/request ledger/typed bridges и once-set input/result/approval. `PREPARED` содержит отдельную Studio version, а не core UUID в Studio FK; эта версия до согласования не одобрена. `POST .../approve` связывает exact preparation hash, Studio ID/hash и human actor. Сервис, общий approved-reader и worker повторно проверяют источник, site target, media approval и bridge. `GET .../preview` использует серверный renderer, scoped media URL и CSP без скриптов.

Содержательное изменение даёт `SUBSTANTIVE_PROPOSED` и Writer revision task в `BLOCKED`: WCM consent не разрешает платный Writer run. `POST .../rebind` допускает только новую одобренную Writer version той же статьи, полностью покрывающую предложенный текст/CTA; создаёт новый intent/Studio/hash без модели и без переноса старого approval. `POST .../cancel` отзывает квоту; поздний ответ остаётся evidence, но не становится активным результатом. Богатые WP update/restore относятся к B и явно отклоняются до отдельной реализации.

Миграция `20261203_0046` добавляет тип задачи, пять WCM-таблиц и nullable `remote_media` receipts в существующей очереди WordPress. Старые payload/hash/approval не backfill-ятся. Downgrade берёт эксклюзивные locks, включая таблицу WP operations, и отказывается при наличии новой истории вместо её удаления.

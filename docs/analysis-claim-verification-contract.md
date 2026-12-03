# Проверяемые числовые утверждения AI — контракт v1 (#113)

## Область гарантии

Сервер проверяет отдельные структурированные расчёты по точным замороженным источникам. Он не доказывает истинность произвольного свободного текста. Summary, findings, interpretations, recommendations, experiment ideas и label числового утверждения имеют статус UNVERIFIED, даже если отдельно проверенная арифметика верна.

`VERIFIED` означает только совпадение объявленного структурированного значения с приложением определённым расчётом, его source IDs, единицами и границами применимости. Это не принятие отчёта, не доказательство маркетингового эффекта, не разрешение действия или публикации. Отчёт остаётся DRAFT до решения владельца. Старые отчёты, решения, исходные ответы и provenance не переписываются.

## Замороженные источники и каталог

`input_snapshot.claim_metric_sources` хранит точные ID и значения всех выбранных immutable metric snapshots: publication ID, channel, observed_at и исходные RAW_FIELDS. Выбираются только источники кампании, уже входящие в evidence allowlist; новых обращений к провайдерам нет. Включаются historical KPI/experiment snapshot IDs, а не только текущая последняя метрика.

`input_snapshot.claim_catalog` содержит version1, digest, source records и серверные calculation records. Source IDs имеют вид `metrics_snapshot:<id>`, `publication:<id>`, `kpi:<id>`, `experiment:<id>`. Calculation IDs фиксируют конкретную операцию и её входы: observation value/ratio, observed sum, KPI value/target comparison, разница двух KPI или двух групп завершённого эксперимента. Модель выбирает готовый calculation ID и все его source IDs. Модель не задаёт произвольную формулу, единицу или готовое производное значение, которому сервер должен поверить.

Каталог строится из сырых исходных значений и определений. Значения `kpi_evaluations.observed_value`, `result_data.mean`, `absolute_delta`, `percent_delta`, а также model output не используются как арифметическая истина. При проверке сервер заново воспроизводит каталог и сравнивает его с замороженным; несоответствие даёт CATALOG_INTEGRITY. Полный каталог и исходные данные входят в immutable snapshot digest. Canonical context algorithm остаётся v1, а interpretation contract повышен до `marketing-analysis-context-v2-structured-claims`; старый interpretation contract честно даёт UNKNOWN, без backfill и автоматического платного перерасчёта.

## Арифметика, единицы и достаточность

Суммы, разности и сравнения используют целые числа/точные rational operands. Результаты отношений, средних и процентов имеют явно заданную Decimal representation: шесть знаков, ROUND_HALF_EVEN. Сохраняются точные numerator/denominator и method. Проверка заявленного числа сравнивает Decimal-значения, не float и не неявный tolerance. Например 25 и 25.000000 эквивалентны; 0.33 не является точным заявлением для опубликованного результата 0.333333.

До построения Fraction проверяются длина coefficient и exponent: поддерживается не более 120 цифр/разрядов. Строки вроде 1e999999999 не запускают огромную степень или расход памяти: результат REJECTED/NUMERIC_RANGE_UNSUPPORTED. Модель не может обходить ограничение короткой exponential notation.

NULL и измеренный 0 различаются. Отсутствие значения, нулевой знаменатель, нулевой baseline для процентного изменения или неполное необходимое покрытие дают INSUFFICIENT_DATA с причинами. Для CTR/ER каждая публикация должна отдельно иметь положительный denominator и все numerators; числитель строки с нулевой экспозицией не добавляется к экспозиции другой публикации. Полная KPI-оценка требует полного покрытия подходящих публикаций своего периода/канала. Наблюдаемая сумма по доступным данным имеет отдельный scope OBSERVED_ONLY_NOT_CAMPAIGN_TOTAL и явное coverage; она не называется итогом всей кампании.

Сравнение использует одну метрику/единицу, непересекающиеся публикации, согласованные каналы, упорядоченные окна одинаковой длительности. Обе границы окна включены; поэтому соприкосновение end==start также считается перекрытием. Несопоставимые окна/когорты, отсутствующие источники или наблюдение вне периода запрещают VERIFIED для сравнения.

Даже арифметически VERIFIED сравнение имеет scope DESCRIPTIVE_FROZEN_SNAPSHOT_COHORT_ARITHMETIC_NOT_PERIOD_EFFECT и видимую причину OBSERVATION_AGE_NOT_STANDARDIZED. Равные календарные окна не означают одинаковый возраст публикаций при замере или одинаковые условия. Это разница замороженных значений групп; она не доказывает эффект периода. Политика стандартизации возраста и критерии маркетинговой достаточности относятся к #114.

## Описание, корреляция и причинность

`assertion_type` различает DESCRIPTIVE, CORRELATION и CAUSAL. В текущем каталоге подтверждается только описательная арифметика. Корреляция без проверенной парной выборки/метода получает CORRELATION_NOT_ESTABLISHED. Причинное утверждение получает CAUSAL_NOT_ESTABLISHED: завершённый MarketingExperiment и намерение изменить контент сами по себе не подтверждают randomization, фактическое исполнение или сопоставимость условий. Произвольный boolean в старом результате не разрешает причинный вывод.

Неправильные проценты, вымышленные метрики/ID и неверные source sets маркируются REJECTED. Недостаточные данные маркируются INSUFFICIENT_DATA. Эти результаты сохраняются с computed/asserted values и причинами; UI показывает счётчики и каждое утверждение. Маркировка не запускает скрытый repair-вызов модели. Если numeric_claims отсутствует, проверенных числовых утверждений нет; свободный текст остаётся UNVERIFIED.

## Сохранение исходного ответа

Специализированный worker использует SDK output_type=None и получает исходный текст. До JSON parsing, schema validation и application validation он коммитит MODEL_RESPONSE receipt в AgentRun.output_data.model_response_attempts. JSON parser отклоняет duplicate keys, не-JSON, NaN и Infinity; исходный текст сохраняется и при этих ошибках. Дополнительный RESPONSE_VALIDATION event с тем же receipt_id содержит stage, registered codes и результаты структурированной проверки.

Provider response metadata ограничены output, response_id и usage. HTTP headers, client configuration, API keys и произвольная exception prose не сохраняются. При отсутствии ответа из-за transport/SDK error явно фиксируется response_available=false и зарегистрированный тип ошибки, без вымышленного исходного текста. Модельный текст может содержать конфиденциальные данные самого отчёта: это закрытое доказательство для имеющего доступ владельца, а не диагностическая строка или инструкция модели.

SQL trigger запрещает переписывать, сокращать или удалять ранее записанный prefix массива receipts/checks через UPDATE; разрешено только добавление событий. Другие terminal поля Task/Run не меняются ради записи receipt. Поздний ответ после отмены сохраняется как evidence, но не становится результатом отчёта и не запускает следующий платный запрос. Итоговый claim_verification связан с analysis ID, AgentRun ID, receipt ID, input snapshot digest и catalog digest; после установки его UPDATE запрещён.

Первоначальные HTTP/model authorization gates и #112 consent/budget не расширяются. На parsing/schema failure действует существующий максимум одного repair, общий лимит reanalysis — 2 запросa на все retries/runs. Числовая маркировка выполняется сервером без дополнительных model calls. Миграция 0044 добавляет только nullable verification column и UPDATE guards; legacy данные не обновляются. Downgrade при новой verification/raw-response history отклоняется без потери данных. Преднамеренное администрирование хранения вне продуктовых API не объявляется невозможным; тестовые DELETE выполняются только в валидированной отдельной *_test БД, без отключения guards рабочего окружения.

## Приёмка

Регрессии покрывают вымышленные показатели/источники, неверные проценты и единицы, точную рациональную арифметику, NULL/0, zero exposure/denominator/baseline, отсутствие данных, несовместимые и касающиеся inclusive окна, различия каналов/когорт, ложные causal/correlation claims и выход чисел за поддерживаемый диапазон. Worker-регрессии доказывают сохранение raw parse/schema failures и repair attempts, immutable prefix/verification, поздний отменённый ответ, неизменность frozen inputs и отсутствие скрытых платных repair для отвергнутой арифметики. Populated 0043→0044 rehearsal сохраняет legacy approval/input/provenance и проверяет guarded downgrade.

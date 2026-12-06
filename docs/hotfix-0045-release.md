# Подготовка подписанного hotfix 0045

Ограниченный маршрут выпуска выбирает только один из двух закреплённых профилей 0045. Он не меняет
приложение, действующий Windows-контур или допуск к deployment.
Инфраструктурная ветка основана на `de99638731b3c08339f2375eaaee425ce3c07b02`;
исходники приложения для сборки берутся отдельно, только из указанного ниже SHA.

## Исторический профиль V1: неизменные идентификаторы

- Приложение: `e8b5517ec75cfa059f638f3ee2dadaed361d16c4`.
- Дерево приложения: `030b8d5f3f244cf88b05b1478e7d60db85419225`.
- Принятая 0045 и ожидаемый работающий source: `b17f629fcb3d354b2c41ef137db4a434ddfec90f`.
- Схема: `20261203_0045`; миграции в этом hotfix отсутствуют.
- CI приложения: `47565120289`, номер `893`, attempt `1`, событие `push`,
  ветка `codex/hotfix-0045-cta-17553-e8b5517`, все пять jobs успешны.
- Maintenance-ветка: `release/0045`; её единственный разрешённый merge имеет
  родителей `[b17, e8]` и точно то же дерево, что `e8`. Для M также обязателен
  успешный push-CI ветки `release/0045` со всеми пятью jobs; CI893 сохраняется
  отдельным доказательством исходного e8.

## Цепочка доверия

```text
protected release/0045 от b17 -> owner-accepted PR с head e8 -> merge M
CI893(e8) + принятое main SHA инфраструктуры -> checkout e8 -> два GHCR digest
-> SBOM/provenance + OIDC signatures -> ручное production approval владельца
-> подписанный receipt -> локальная полная проверка -> review-only binding
```

Существующий основной маршрут workflow сохраняется. Будущее принятие
инфраструктурного PR в main также запустит обычный main CI и автоматический
Release images для текущего main (с 0046). Эти отдельные образы не входят
в hotfix; deployment не происходит. Такой merge требует отдельного разрешения.

Ручной hotfix-маршрут
работает только из доверенного `main`, в первой попытке, с фиксированным app SHA;
ввод произвольного ref, image, digest или исходного release не предусмотрен.
Контрольный checkout и checkout приложения разделены. SHA приложения,
acceptance merge и SHA инфраструктурного workflow не подменяют друг друга.
Код приложения 0046 не является build context этого маршрута.

## Действия, требующие отдельного разрешения

1. Рассмотреть инфраструктурный diff, выполнить его обязательный CI и принять
   инфраструктурный PR штатно. Это не включает принятие приложения 0046 в hotfix.
2. Создать `release/0045` от точного b17 и применить отдельно рассмотренный
   `infra/release/hotfix-0045-protection.json` с административным разрешением
   владельца. Сначала защита, затем PR. Шаблон сам не меняет настройки GitHub.
3. Рассмотреть PR с точным head e8 в `release/0045`, сохранить обязательные
   checks/PR/conversation gates и выполнить отдельно разрешённый normal merge.
   Rebase/cherry-pick не заменяют исходный e8; последующие изменения ветки
   блокируют этот однократный маршрут. Owner merge не означает правило двух
   независимых reviewers: проект сохраняет существующую модель одного владельца.
4. Отдельно разрешить запуск сборки/подписи. Job получает чтение contents,
   Actions и PR; только job сборки/подписи получает packages:write и id-token:write.
   PAT, production credentials, SSH и административные credentials в Actions
   не добавляются.
5. Владелец afkochnev лично проверяет manifest и подтверждает production job.
   Подписывается точный просмотренный artifact; bypass и повторная попытка
   approval не заменяют новое решение владельца.

## Проверка и предел допуска

Для каждого `image@sha256:...` используется существующая точная cosign identity
`https://github.com/afkochnev/iteam-ai-marketing/.github/workflows/release-images.yml@refs/heads/main`
и issuer `https://token.actions.githubusercontent.com`. Проверяются digest,
AMD64/ARM64, SBOM/provenance, BUILD_SHA, OCI revision и схема 0045.
Receipt проверяется с точной identity существующего `approve-release.yml@refs/heads/main`,
с привязками к workflow/build/approval run, первой попытке, owner approval и сроку
действия не более одного часа. Просроченный receipt не заменяется локальным JSON.

Полная проверка фактической main/maintenance/environment policy обязательна
локально перед подготовкой binding. Она требует уже авторизованного владельцем
чтения protection/environment API. Встроенный токен Actions и установленный
GitHub-коннектор не получают административных прав ради этой проверки.
Недоступная или неполная policy означает отказ, а не допуск. Успешная подпись
образов сама по себе не подтверждает policy и не разрешает deployment.

Новый helper готовит отдельный review-only binding непосредственно из повторно
проверенного signed receipt. Он не принимает произвольный «verified JSON»,
не пишет `windows/release-binding.json`, не присваивает registry digest локальному
image ID и не заявляет совместимость с прежним exact-b17 rollout adapter.
Старые 0028 и exact-b17 guards не расширяются. Реальный Windows-допуск,
инвентаризация/откат и deployment требуют отдельного рассмотрения и разрешения.

В рамках этой подготовки разрешены только локальные адресные unit/contract
проверки с fixture API/registry/signature responses. Реальные workflow runs,
изменение refs/settings, сборка/подписание, deploy и WordPress не выполняются.

## Отдельный профиль CTA с диагностикой

Новый профиль `cta-diag-0515-v2` добавлен отдельно от исторического `cta-e8-v1`.
Ввод произвольного SHA, дерева, ветки или digest не добавлен. Значение по умолчанию
и поля старых source/manifest/receipt/binding V1 сохранены. Старые receipts и CI899
остаются историческими доказательствами; этот профиль не повторяет CI899 и не
превращает его в успешный gate. Текущий branch-head gate также сохраняется.

| Привязка | Закреплённое значение V2 |
| --- | --- |
| Приложение | `0515ac427b5ff7cdeac642d98c2a4184b8ffa5a9` |
| Дерево приложения | `12f531965e6902d0c08c33b2853a3fb2f7ca5252` |
| Единственный родитель приложения | `e8b5517ec75cfa059f638f3ee2dadaed361d16c4` |
| База будущего acceptance merge | `af4a7e507884cce6da5de1f20f77452b023da74c` |
| Push CI исходного приложения | `47581875538`, №900, `infra/ci899-safe-diagnostics`, attempt 1 |
| Работающая исходная версия | `b17f629fcb3d354b2c41ef137db4a434ddfec90f` |
| Схема | `20261203_0045`, без миграции |

Для V2 будущий owner-accepted merge M2 должен иметь ровно родителей
`[af4a7e50..., 0515ac42...]` и дерево `12f53196...`. Release branch должен оставаться
на M2. Отдельный push CI этого M2, attempt 1, должен впервые пройти все пять
обязательных checks. Успешные CI900/901 диагностического PR132 не подменяют
CI принятого merge. SHA M2 и номер его CI сейчас не выдумываются.

Идентификатор профиля и SHA256 всего набора pins включены в source V2, manifest V2,
verified result V2 и review-only binding V2. Signed receipt сохраняет прежнюю
оболочку и подписывает manifest вместе с этим source. Проверка пересобирает
ожидаемый manifest по выбранному allowlisted профилю; смешанные V1/V2 artifacts,
деревья, CI, родители и профильные hashes отвергаются.

Workflow `release-images.yml` получает только выбор `release_profile` из двух ID.
Лишь после полной проверки source job передаёт закреплённые SHA/дерево downstream;
checkout, BUILD_SHA, OCI revision, tags и имена artifacts относятся к этому SHA.
`approve-release.yml` требует тот же профиль, прежний production owner approval,
точные review bytes и прежнюю доверенную cosign identity. Нормальный main-маршрут
и его права не изменены; main/0046 не становится build context hotfix.

Локальные команды `hotfix_0045_release.py` и `hotfix_0045_binding.py` принимают
`--profile cta-diag-0515-v2`; без флага по-прежнему выбран V1. Binding остаётся
`PREPARED_FOR_REVIEW_NOT_ADMITTED`, все флаги допуска/установки false. Новый профиль
не устанавливает Windows adapter и не разрешает deployment.

Этот инфраструктурный diff сначала требует review и отдельного разрешения на PR
с обязательными проверками. Принятие инфраструктуры, принятие PR132 и запуск
сборки/подписи — последующие отдельно согласуемые действия. Владелец лично
подтверждает точный manifest; локальная подготовка не имитирует его approval.

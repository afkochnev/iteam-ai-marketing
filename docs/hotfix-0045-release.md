# Подготовка подписанного hotfix 0045

Этот diff добавляет один ограниченный маршрут для CTA hotfix. Он не меняет
приложение, действующий Windows-контур или допуск к deployment.
Инфраструктурная ветка основана на `de99638731b3c08339f2375eaaee425ce3c07b02`;
исходники приложения для сборки берутся отдельно, только из указанного ниже SHA.

## Неизменные идентификаторы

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

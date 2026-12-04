# Инвентаризация сайта: приёмка первого среза B

Сохранённые подтверждённые размещения теперь показывают точную связь Writer → подготовка → Studio → квитанция. Страницы без такой связи обозначены `UNVERIFIED`; отсутствие наблюдения тела или HTTP-доступности ссылок остаётся `NOT_OBSERVED`. Каталог всегда частичный. Этот срез не создаёт модельные задачи, согласования или CMS-операции и не открывает обновление/восстановление.

Рабочий источник приёмки: `4fc7acb9f7b292a2a993bf52fda0a560bbf721b7`, дерево `353275eb75d4e070d95eb4ca35cd875971c7893b`; 717 файлов привязаны к digest `fae6a66a3e0b05d8b2ff2a095bd676ce326d5c289c5256b72670509db20ce77e`. Последующая совместимость тестового контура меняет только harness/CI/docs; байтовая эквивалентность продукта сохранена в [PRODUCT-EQUIVALENCE.json](website-inventory-2026-12-04/PRODUCT-EQUIVALENCE.json).

| Фактическая проверка | Результат и границы |
| --- | --- |
| PostgreSQL/Redis | 90 тестов PASS в новом одноразовом контуре |
| Frontend | Сборка PASS; локально 481 тест, types/lint PASS |
| Playwright | Реальные API и обычный вход: desktop 1440×1100 и mobile 390×844 PASS; подмена API-ответов отсутствует |
| Сохранность | Девять исходных таблиц проверены после desktop; отдельные READ ONLY снимки всех 65 public-таблиц совпали до/после mobile |
| Границы | Реальных модельных/CMS-вызовов и рабочих изменений 0; cookies/storage/HAR/trace не экспортировались |

Данные и квитанции явно синтетические: существующие service/Worker, approvals и lease-переходы проверялись с локальным transport double. Реальный WordPress roundtrip этим срезом не заявляется. Исходные отказы инфраструктуры сохранены: исчерпание Docker address pool, недостающий `PYTHONPATH`, недоступность опубликованного порта на internal-сети Windows. Продолжения не повторяли пройденные тесты и не меняли продукт. Все созданные службы остановлены, ресурсы и защищённая синтетическая контрольная копия сохранены без удаления.

Полный локальный allowlist/ZIP хранится отдельно. Его descriptor содержит только исходный SHA плана и метаданные файлов; operational environment/login, private, дампы, зависимости и состояния браузера исключены. [Исходный независимый review](website-inventory-2026-12-04/PRE-RUN-REVIEW.json) явно отделяет статическую проверку от последующей реальной приёмки.

Снимки элемента содержат закреплённую навигацию и не являются полноэкранными снимками. На mobile отдельно проверено отсутствие горизонтального переполнения документа.

![Desktop: подтверждённая и неподтверждённая страницы](website-inventory-2026-12-04/desktop.png)

![Mobile: частичная инвентаризация и неизвестные наблюдения](website-inventory-2026-12-04/mobile.png)

Body/link-наблюдения, предложения с diff и новое согласование update/restore относятся к следующему срезу. Дублирование, тематические пробелы и смысловое устаревание не объявлены проверенными; весь этап B ещё не завершён.

The [root public-package review](website-inventory-2026-12-04/PUBLIC-PACKAGE-ROOT-REVIEW.json) independently verified the immutable 234941-byte archive, all 23 entries and the allowlist. Its RAM-only scan of four exact disposable operational values found no export; the values themselves are not in the receipt. The [harness delta review](website-inventory-2026-12-04/HARNESS-DELTA-ROOT-REVIEW.json) also verified the nine code hashes and all 457 product files against the accepted source.

# Выражения мер и фильтры метрик публичных dbt-проектов — E6a (ADR 0013), 2026-11-21

Это исследовательский срез [E6a](../adr/0013-entry-points-to-proven-path.md): какие
выражения мер и фильтры метрик встречаются в сохранённых артефактах трёх публичных
dbt-проектов и какой следующий объём имеет смысл проверять. Это не production acceptance и
не заявление о завершённом human- или model-review.

Главный результат: в фиксированном корпусе из 54 метрик текущий resolver даёт 10 метрик без
гэпов проекта; все 10 разрешаются на собственной таблице семантической модели и все 10
попадают в доказанные строки паритета. Распределение первой десятки по записям — `9 + 0 + 1`:
jaffle-shop, jaffle-sl-template и MetricFlow tutorial соответственно.

## Как читался корпус

dbt заново не запускался. Использованы сохранённые артефакты F4 и записи
`tests/fixtures/dbt_semantic_manifest/public/*.json`. Дайджест каждого артефакта сверялся с
записью; артефакты jaffle-проектов не копируются в репозиторий. После этого
`scripts/dbt_corpus.py again --record ... --artifact ...` перерешил записи текущим кодом, а
команда

```text
python scripts/dbt_corpus.py survey --record RECORD --artifact ARTIFACT
```

вывела гэпы по путям, оканчивающимся на `.expr`, с агрегацией и текстом выражения. Числа ниже
сверены с `.tmp/e6a/survey_*.txt`, `.tmp/d4/public_table.py` и сохранёнными артефактами
`.tmp/f4/artifacts/*.semantic_manifest.json`. Гэп проекта — по правилу теста F4: из результата
исключены только строки, которые решает внешний контракт (`relation.table`,
`time.column-name`, `time.column-expr`); время из произвольного выражения остаётся гэпом
проекта.

Выход `again` для трёх записей (`jaffle_shop`, `jaffle_sl_template_unnested`,
`metricflow_tutorial`) byte-identical соответствующим JSON-записям в fixtures. Команда `survey`
считает выражения; таблица `where_filter` ниже получена отдельным чтением JSON
(`.tmp/e6a/survey_filters.py`), а не выдачей `survey`.

Общий вывод survey по путям `.expr` шире меры: jaffle-shop — 10 гэпов в 10 из 23 метрик,
jaffle-sl-template — 19 в 13 из 18, tutorial — 8 в 8 из 13. Таблица ниже считает только
`gap.external_construct_unsupported` с причиной «a column that is not one lower-case
identifier» на выражении меры: это 23 метрики из 54. Derived quotient в jaffle-shop и
выражения времени в этот счёт не входят.

## Три числа E6

| Проверка | Результат | Что именно означает |
|---|---:|---|
| Без гэпов конструкций текущего resolver | **10/54** | 10 метрик не имеют гэпа проекта в записи F4 |
| Контракт на собственной таблице семантической модели | **10/10** | внешний `dm.public_grain` заменён на таблицу модели; relation/time-контракт больше не является причиной остановки |
| Доказанный паритет | **10/10** | для агрегации, класса типа, диалекта и формы есть строка в текущей матрице `PROVEN_PARITY` |

Это контроль индивидуального и накопительного эффекта: второй и третий знаменатели — десять
кандидатов из первого числа, а не новые независимые 54. Это не оценка применимости dbt в целом:
корпус состоит из трёх учебных/шаблонных проектов, а jaffle-shop прочитан dbt-core 1.12.6 в
обход его требования `>=2.0.0`; шаблон — с флагом
`require_nested_cumulative_type_params: false`. Подробный исходный срез — [F4](DECISIONOPS_DBT_PUBLIC_2026-11-10.md)
и [D4](DECISIONOPS_DBT_COVERAGE_2026-11-13.md).

Проба собственной таблицы в `.tmp/d4/public_table.py` офлайн: для каждой модели строится
контракт на её `schema.alias`. В нём задан PostgreSQL, колонка времени имеет тип `date`
и служит единственным ключом grain, колонки мер имеют тип `numeric(18,2)`. Оба результата
`10/10` относятся к этим объявлениям. Фактические типы в хранилищах проектов не измерялись.

## Выражение меры: три наблюдённые формы

| Форма | Агрегация | jaffle-shop (V2) | jaffle-sl-template | tutorial | Всего |
|---|---|---|---|---|---:|
| `1` — счёт строк | `sum` | 5: `orders`, `new_customer_orders`, `large_orders`, `food_orders`, `drink_orders` | 4: `orders`, `food_orders`, `large_order`, `orders_fill_nulls_with_zero` | 2: `new_customers`, `transactions` | 11 |
| `CASE WHEN <условие> THEN <колонка> ELSE 0 END` — условная сумма | `sum` | 4: `food_revenue`, `drink_revenue` и их доли `food_revenue_pct`, `drink_revenue_pct` | 2: `food_revenue`, `food_revenue_pct` | 5: `alterations`, `cancellations`, `cancellation_rate`, `cancellations_mx`, `quick_buy_amount_usd` | 11 |
| `CASE WHEN <условие> THEN TRUE ELSE FALSE END` | `sum_boolean` | — | — | 1: `quick_buy_transactions` | 1 |

Условие условной суммы — одна колонка и, кроме jaffle-shop, одно сравнение с литералом:

| Проект | Условие | Колонка суммы |
|---|---|---|
| jaffle-shop | булева колонка без сравнения: `is_food_item`, `is_drink_item` | `product_price` |
| jaffle-sl-template | `is_food_item = 1` | `product_price` |
| tutorial | `transaction_type_name = '<строка>'` — `alteration`, `cancellation`, `quick-buy` | `transaction_amount_usd` |

В корпусе не встретились арифметика над колонками, функции, `COALESCE`, условная сумма без
`ELSE` или с `ELSE`, отличным от `0`. Ratio-метрики с гэпом меры используют условную сумму
как числитель; их знаменатель — метрика над одной колонкой.

У 11 из 23 гэп выражения — единственный гэп конструкции. У остальных встречаются фильтр
метрики (7), время из выражения (6, все в jaffle-sl-template), `fill_nulls_with` (2),
`join_to_timespine` (1) и `sum_boolean` (1); классы пересекаются.

## Фильтры метрик: собственная модель и join

В JSON-артефактах у девяти метрик есть по одному `where_filter`. Каждое условие
сравнивает измерение `Dimension(...)` с литералом.

| Проект | Метрика | Измерение | Оператор и литерал | Где измерение |
|---|---|---|---|---|
| jaffle-shop | `food_orders`, `drink_orders` | `order_id__is_food_order`, `order_id__is_drink_order` | `= true` | модель меры (`orders`), колонка |
| jaffle-shop | `large_orders` | `order_id__order_total_dim` | `>= 20` | модель меры, `expr` — `order_total` |
| jaffle-shop | `new_customer_orders` | `order_id__customer_order_number` | `= 1` | модель меры, колонка |
| jaffle-sl-template | `food_orders` | `order_id__is_food_order` | `= true` | модель меры, колонка |
| jaffle-sl-template | `large_order` | `order_id__order_total_dim` | `>= 20` | модель меры, `expr` — `order_total` |
| jaffle-sl-template | `new_customer` | `customer__customer_type` | `= 'new'` | другая модель (`customers`), join |
| tutorial | `cancellations_mx` | `customer__customer_country` | `= 'MX'` | другая модель (`customers`), join |
| tutorial | `transaction_usd_na` | `country__region`, `entity_path=['customer']` | `= 'NA'` | третья модель (`countries`), join в два шага |

Шесть фильтров обращаются к измерению той же семантической модели, что и мера. Три требуют
join; у `transaction_usd_na` путь проходит две связи. У всех шести собственных фильтров ещё
есть гэп выражения меры (`sum` по `1`).

## Что именно описывает документация dbt/MetricFlow

| Область | Официальная документация | Следствие для этого среза |
|---|---|---|
| `expr` меры | [Measures](https://docs.getdbt.com/docs/build/measures?version=2) описывает `expr` как имя колонки или SQL-выражение; legacy `measures` помечены deprecated. [Creating metrics](https://docs.getdbt.com/docs/build/metrics-overview) описывает simple metric как агрегацию column expression. | `CASE` и `1` — допустимые platform-specific SQL expressions, а не ошибки dbt. Текущий resolver намеренно принимает только один lower-case identifier и исключает SQL value words (`true`, `false`, `null` и т. п.); остальное получает `gap.external_construct_unsupported`. |
| Legacy/V1 | Мера живёт в `semantic_models[].measures[]`; simple metric ссылается на неё через `type_params.measure`; legacy filter сохраняется в соответствующем metric/measure path. | Именно эти JSON-пути читаются в сохранённых legacy-артефактах. |
| Latest/V2 | [Latest YAML spec](https://docs.getdbt.com/docs/build/latest-metrics-spec) поддерживается dbt v1.12/v2: `models[].semantic_model`, simple metric с `type: simple`, `agg`, `expr`, `filter` на верхнем уровне; `type_params` в новом YAML-синтаксисе продвинуты на верхний уровень и deprecated. | Входной YAML и сериализованный artifact могут иметь разные пути; survey считает фактический путь артефакта. |
| Фильтр | В [обзоре metrics](https://docs.getdbt.com/docs/build/metrics-overview) `filter` задаётся Jinja-ссылкой на entity, dimension, time или metric. | Фильтр — семантическое условие графа, не произвольный текстовый `WHERE`, поэтому его нельзя безопасно свести к колонке без проверки адресации. |
| Join | [Join logic](https://docs.getdbt.com/docs/build/join-logic) строится по entities; MetricFlow разрешает измерения/метрики через semantic graph. [About MetricFlow](https://docs.getdbt.com/docs/build/about-metricflow?version=2) описывает построение SQL из YAML-определений и фильтров. | Три join-фильтра в корпусе семантически относятся к графу платформы, но не поддерживаются текущим ограниченным resolver. |

Таким образом, документация dbt отвечает на вопрос «что платформа принимает», а inventory и
resolver — на более узкий вопрос «что этот проект может типизированно доказать для контракта и
двух диалектов». Совпадение SQL-синтаксиса не является доказательством паритета.

## Решение об объёме E6b и E6c

**E6b — выражение меры.** Проверять две формы, которые дают наибольший воспроизводимый
выигрыш:

1. `1` под `sum`: верхняя оценка — **13/54** без оставшихся гэпов конструкций;
2. `CASE WHEN ... THEN <column> ELSE 0 END` под `sum`: вместе с первой формой — до **21/54**.

Это верхние оценки по текущим записям: за снятым гэпом может остаться фильтр, время из
выражения, `fill_nulls_with`, join или другой construct gap, а затем требуется строка
паритета для конкретного типа, агрегации и диалекта. `CASE ... THEN TRUE ELSE FALSE END` под
`sum_boolean` в E6b не входит; арифметика, функции и новые формы `ELSE` также остаются гэпами.

**E6c — фильтр метрики.** После E6b поддержать только фильтр по измерению собственной
семантической модели. Это даёт верхнюю оценку до **25/54**: шесть таких фильтров есть в
корпусе, но два из них в jaffle-sl-template одновременно упираются во время из выражения;
в прогнозе после E6b это может открыть ещё четыре. База, измеренная в E6a, — **10/54**.
Фильтры через join, включая двухшаговый, оставить
именованным гэпом до отдельного доказательства entity-графа, SQL-паритета и границ
кардинальности.

## Классы паритета и точность доли

Паритет читается по имени типа, которое отдаёт движок: PostgreSQL — по `format_type`,
ClickHouse — по имени из `system.columns`. Поэтому `BIGINT` ClickHouse сопоставляется с
`Int64`, а `DECIMAL(18,2)` — с соответствующим decimal-классом; неизвестное написание не
получает класс по догадке. Это устраняет ложную advisory-находку о неточном члене доли для
`BIGINT`, но не доказывает новые типы.

Текущая матрица содержит 654 доказанные строки: по 327 в контекстах `postgres.date` и
`clickhouse.date`, включая legacy и V2 формы. Строка матрицы означает совпадение значения
MetricFlow и reference SQL на конкретном движке, типе, grain и форме ratio; она не означает
универсальную эквивалентность произвольного SQL. Поэтому `10/10` в третьем числе — доказанный
паритет десяти уже свободных метрик, а не паритет всех 23 выражений меры.

Границы D1 также остаются явными. Живая проба PostgreSQL 16.15 отвергла `dec(0)`,
`pg_catalog.numeric(1001,2)` и `"numeric"(18,1001)`, но приняла `numeric(1,1000)` и
`numeric(1000,1000)`. Для деклараций ClickHouse сохраняется правило регистра имён семейств:
`int64` распознаётся; в `system.data_type_families` у `Int64` стоит
`case_insensitive = 0`, у `BIGINT` — `case_insensitive = 1`. Модель класса читает имена и не
проверяет DDL; эти факты задают границу классификации, а не дополнительное доказательство
паритета.

Ограничения результата: живой Greenplum/Greengage не запускался; артефакты — снимок трёх
публичных dbt-labs проектов; новый dbt-прогон для этого обзора не выполнялся. Следующий
реализационный срез должен добавить тесты границ (`NULL`, типы, время), прогнать обе формы на
PostgreSQL и ClickHouse и заново разрешить сохранённый корпус. Синтетический/model review и
human acceptance этим документом не заявляются.

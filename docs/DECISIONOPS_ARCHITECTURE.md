# Auto_BI DecisionOps — целевая архитектура

**Статус:** runtime клина release-gate реализован; платформенные модули после пилота не начаты
**Последнее обновление:** 2026-09-02
**Аудитория:** разработчики, analytics engineers, владельцы data platform
**Первый поставляемый продукт:** Analytics Release & Evidence Gate

Этот документ — нормативная архитектура нового проекта. Текущий дизайн
унаследованного dashboard compiler остаётся в [ARCHITECTURE.md](ARCHITECTURE.md),
а решение о форме нового проекта — в
[ADR 0003](adr/0003-decisionops-additive-control-plane.md). Стратегический
исследовательский вход сохранён как архивный срез в
[`DECISIONOPS_STRATEGY_2026-08-21.md`](history/DECISIONOPS_STRATEGY_2026-08-21.md).

## Содержание

- [Контекст и baseline](#1-контекст-и-измеренный-baseline)
- [Архитектурный результат](#2-архитектурный-результат)
- [Обязательные инварианты](#3-обязательные-инварианты)
- [Границы системы](#4-границы-системы)
- [Архитектурный стиль](#5-архитектурный-стиль-и-зависимости)
- [Карта модулей](#6-целевая-карта-модулей)
- [Доменные контракты](#7-доменные-контракты)
- [Release & Evidence Gate](#8-analytics-release--evidence-gate)
- [Evidence architecture](#9-evidence-architecture)
- [Security и governance](#10-security-и-governance)
- [Persistence](#11-persistence-и-execution-evolution)
- [Interfaces](#12-interfaces-и-совместимость)
- [Observability](#13-observability)
- [Привязка к текущему коду](#14-использование-текущего-кода)
- [Verification strategy](#15-verification-strategy)
- [Последовательность поставки](#16-последовательность-поставки)
- [Риски](#17-риски-и-решения)
- [Открытые решения](#18-открытые-продуктовые-решения)
- [Bootstrap acceptance](#19-bootstrap-acceptance)
- [Источники](#20-источники)

## 1. Контекст и измеренный baseline

Новый проект создан из tracked-состояния `D:\Auto_BI` на commit
`b4bfa1d47db013b4529c8355da57c5e637a102d9`. Исходный checkout имел два
untracked presentation artifact; они, `.env`, виртуальные окружения, кеши и
логи не переносились. Копия стратегии имеет SHA-256
`69823b008dd98e0df5dd7fb4d324b6608afc927b88dee430b4fb83568be11f4f`.

| Показатель | Текущий checkout | Следствие |
|---|---:|---|
| Tracked-файлы | 324 | Это зрелый fork, не greenfield rewrite |
| Python source | 82 файла / 20 824 физических строки | Новый слой должен быть additive |
| Python tests | 100 файлов / 27 960 физических строк | v1 regression suite остаётся обязательной |
| Package | `autobi-agent` 0.5.0 (на bootstrap; теперь `0.10.0`, source-only GitHub release, ADR 0014) | Имя пакета не меняется |
| Runtime | Python 3.12+, FastAPI, Pydantic, sqlglot, SQLite | Нового framework в MVP не требуется |
| Primary path | ClickHouse + Superset | Первый live gate углубляет этот путь |
| Secondary path | Greenplum + DataLens | Используется для cross-target contracts |

Физические строки отличаются от чисел в стратегическом документе более чем на
10%, вероятно из-за другой метрики LOC. Для планирования используются текущие
файлы и реальные архитектурные швы, а не старые оценки размера.

## 2. Архитектурный результат

Auto_BI DecisionOps — modular monolith, который выпускает аналитический продукт
как проверяемый артефакт. Первый вертикальный путь принимает base/candidate
семантику, набор защищаемых вопросов и dashboard specs, выполняет детерминированные
проверки и возвращает verdict вместе с воспроизводимым evidence bundle.

```text
semantic/model change
        +
protected decision products / verified questions
        |
        v
Analytics Release & Evidence Gate
        |
        +--> semantic + impact diff
        +--> SQL/security/physical checks
        +--> result reconciliation
        +--> BI compile contracts
        |
        v
verdict + evidence bundle + owner impact report
```

Продукт не начинает с scheduler, PostgreSQL, MCP, нового UI, новых BI-адаптеров
или write-actions. Эти возможности не нужны, чтобы доказать первый customer
outcome: безопаснее и быстрее выпускать изменения семантики и BI.

## 3. Обязательные инварианты

1. `DashboardSpec` остаётся presentation/query IR и не получает поля lifecycle,
   approvals или evidence.
2. Существующий `BIAdapter` остаётся контрактом remote mutation; release gate не
   вызывает `BIAdapter.build()`.
3. Формулы, joins, policy decisions, trust level и gate verdict вычисляет код,
   а не LLM.
4. Каждый run до исполнения фиксирует точные версии product spec, semantic
   snapshots, policy и среды.
5. Factual claim без валидного `evidence_ref` не попадает в governed или
   certified output.
6. Неизвестная или непереносимая семантика становится явным gap; adapters не
   восстанавливают её догадкой.
7. Любой SQL проходит существующие SELECT-only, dialect, RBAC, `EXPLAIN` и
   bounded/full-result controls.
8. `operational_status` и `gate_verdict` — разные поля: технически успешный run
   может завершиться verdict `block`.
9. Evidence content-addressed и канонизирован; одинаковый вход обязан давать
   одинаковые contract hashes.
10. Raw sensitive payload, prompt/message content и result rows не входят в
    telemetry или public evidence по умолчанию.
11. Interoperability реализуется version-pinned adapters; внешний semantic
    standard не становится внутренним public IR.
12. Observation, contribution, association, hypothesis и causal claim — разные
    типы. Causal claim запрещён до отдельного проверенного модуля.

## 4. Границы системы

```mermaid
flowchart TB
    C["CLI · CI · REST later"] --> UC["Application use cases"]

    subgraph CORE["DecisionOps core"]
      UC --> DP["Decision product"]
      UC --> VG["Verification gate"]
      UC --> DR["Decision run"]
      VG --> EV["Evidence + claims"]
      VG --> SG["Semantic gateway"]
    end

    SG --> NS["Native model.yaml"]
    SG --> DBT["dbt / MetricFlow adapter"]
    SG --> OSSIE["Apache Ossie adapter"]

    VG --> SQL["Existing SQL compiler + guard"]
    VG --> ADV["Existing physical advisor"]
    VG --> BIC["Pure BI contract compilers"]
    SQL --> DWH[("ClickHouse · Greenplum")]
    BIC --> SUP["Superset contract"]
    BIC --> DL["DataLens contract"]

    EV --> FS["Filesystem evidence store"]
    EV -. pilot .-> OBJ["Object storage port"]
    DR -. later .-> JOB["JobStore / workers"]
    MCP["Read-only MCP · stdio"] --> UC
```

### 4.1 Trust boundaries

| Граница | Вход считается недоверенным | Обязательный контроль |
|---|---|---|
| CLI/API → application | YAML/JSON, paths, actor context | strict schema, path confinement, authz |
| CLI → offline investigation | `InvestigationPlan`, canonical result files, output path | exact metric coverage, strict budgets, `max_queries=0`, new output directory |
| Semantic source → gateway | внешние manifests/specs | version pin, loss report, fail-closed validation |
| Core → DWH | скомпилированный SQL | SELECT-only guard, DWH role, policy context, budgets |
| Core → BI | target payload | pure contract compile; remote build только вне release gate |
| Core → evidence store | результаты и metadata | classification, redaction, content digest, retention |
| LLM → core | plan/text candidates | typed catalog, preconditions, evidence refs, no authority |

## 5. Архитектурный стиль и зависимости

На первые 90 дней система остаётся одним Python package и одним CLI process.
Границы задаются протоколами и направлением импортов, а не сетевыми сервисами.

```text
interfaces (CLI / REST later)
            |
            v
application use cases
            |
            v
decision · verification · investigation
      |          |             |
      +----------+-------------+
                 v
       semantic · evidence
                 |
                 v
ports: SemanticSource · QueryExecutor · ArtifactStore · Clock · Signer
                 |
                 v
existing Auto_BI + filesystem/SQLite adapters
```

Правила зависимостей:

- domain-модели не импортируют FastAPI, CLI, SQLite, HTTP clients или конкретную BI;
- `verification` оркестрирует ports, но не знает provider payloads;
- `semantic` не импортирует `decision`; обратная ссылка задаётся стабильными refs;
- `evidence` знает типизированные результаты проверок, но не выполняет запросы;
- существующие `agent`, `advisor`, `ir` и `adapters` используются через тонкие
  application adapters;
- новые директории создаются только вместе с первым исполняемым контрактом, а
  не как набор пустых placeholders.

## 6. Целевая карта модулей

```text
auto_bi/
  strict.py              StrictModel(extra="forbid") — унаследованный shared kernel
  refs.py                stable ids и version-pinned refs
  scalars.py             decimal / duration / UTC timestamp / sha256 скаляры
  decision/
    spec.py              DecisionProductSpec и lifecycle enums
    validate.py          cross-contract validation
    impact.py            product/owner/chart impact и эскалация review→block
    use_cases.py         validate / verify / impact application services
  semantic/
    metric_contract.py   governed metric definition
    gateway.py           source protocols, snapshot, gaps
    diff.py              semantic and impact diff
    metricflow.py        dbt semantic_manifest formula resolver (ADR 0008)
    ossie.py             pinned Apache Ossie compatibility adapter
  verification/
    model.py             CheckResult, verdict and policy
    repository.py        VQR contracts и reviewed reference query
    reconcile.py         canonical result comparator
    provenance.py        откуда пришло кандидатное число: attestation и её проверка
    release_gate.py      orchestration only
    bi_contract.py       pure target compile contracts
    pull_request.py      pull-request comment of a run, read back from its bundle (§12.4)
  github_action.py       entry point of the composite GitHub Action `action.yml` (§12.4)
  evidence/
    model.py             bundle/claim/artifact schemas
    canonical.py         JCS bytes and digests
    manifest.py          bundle assembly and referential integrity
    store.py             ArtifactStore protocol + filesystem adapter
    lineage.py           internal edges + OpenLineage projection
  investigation/
    model.py             strict InvestigationPlan, scope, budgets and policy
    data.py              CanonicalMetricResult supplied by a trusted read-only step
    skills.py            four deterministic version-pinned skills, exact decimals; observations or typed gaps
    claims.py            evidence-backed claims and deterministic Markdown blocks
    application.py       offline orchestration and local plan/results/brief artifacts
  jobs/                  starts only after recurring use is proven
  actions/               proposal-only, post-MVP
  mcp/
    server.py            MCP on stdio: 2026-07-28 per request + legacy initialize
    tools.py             validate / impact / verify / evidence / runs as tools
```

Карта сочетает реализованные seams и явно отложенные модули. Пять functional modules
offline investigation alpha получают готовые canonical results,
не получает `QueryExecutor`, DWH/BI adapter, LLM или сетевой transport и пишет новый
локальный каталог. `jobs` и `actions` остаются gated placeholders архитектуры,
а не обещанием текущей реализации; `mcp` — read-only сервер D5 (§12.3).

`refs.py` и `scalars.py` лежат рядом с существующим `strict.py` как shared kernel:
это грамматика идентичности и скаляров из §7.1, у них нет доменного состояния и они
не создают направления зависимости между `decision`, `semantic` и `evidence`. По той
же причине `evidence/canonical.py` не тянет ничего, кроме stdlib: contract-модели
импортируют его ради digest, а не ради evidence-домена.

## 7. Доменные контракты

### 7.1 Общие правила идентичности и версий

- Stable ids — lowercase URI-like строки, например
  `metric://sales/gross_margin_pct` и `decision://sales/weekly_margin`.
- `version` — монотонная доменная версия; Git SHA или provider version хранится
  отдельно как source revision.
- Любой immutable snapshot имеет `sha256:<hex>` digest канонических bytes.
- В canonical contract запрещены `NaN`, infinities и platform-dependent values.
- Денежные, ratio и tolerance values сериализуются decimal-строками, а не
  бинарными float.
- Время хранится в UTC RFC 3339; business timezone/calendar остаются явными
  полями metric contract. У момента (`Timestamp`) одно написание: `YYYY-MM-DDTHH:MM:SS`,
  необязательная дробь секунды любой длины, `Z`; цифры ASCII, `T` и `Z` заглавные, день
  есть в календаре, час 00–23, минута и секунда 00–59, год 0001–9999. Форму проверяет
  грамматика скаляра, а не `datetime.fromisoformat`: тот читает и формы ISO 8601, которых
  нет в RFC 3339, перестаёт читать дробь на шестой цифре, если за ней смещение, и `24:00` — только с
  Python 3.14, так что от интерпретатора зависело бы, держит ли bundle момент. Текст
  момента не нормализуется, в отличие от decimal-строк: `09:00:00Z` и `09:00:00.0Z` — два
  текста одного мгновения ([UTC timestamps](specs/utc-timestamps.md), verifier 115).
- Unknown keys отклоняются существующей моделью `StrictModel(extra="forbid")`.

### 7.2 DecisionProductSpec

`DecisionProductSpec` — внешний контракт над одним или несколькими
`DashboardSpec`. Эскиз `v2alpha1`:

```yaml
api_version: auto-bi.io/v2alpha1
kind: DecisionProduct
metadata:
  id: decision://sales/weekly_margin
  version: 1
  owner: commercial-analytics
  risk_tier: medium
decision:
  question: Почему изменилась валовая маржа?
  consumer: commercial-director
  cadence: weekly
scope:
  metrics: [metric://sales/gross_margin_pct@3]
  dimensions: [region, category]
  time_window: P13W
verification:
  policy: policy://release/default@1
  freshness_max_age: PT6H
  cross_surface_tolerance: "0.000001"
delivery:
  dashboards:
    - ref: dashboard://weekly_margin@7
  brief_formats: [markdown]
actions:
  mode: disabled
```

В alpha-схеме `decision`, `owner`, `metric refs` и verification policy
обязательны. Cadence описывает продукт, но scheduler не входит в MVP.

Списки `scope.metrics`, `scope.dimensions`, `delivery.dashboards` и `delivery.brief_formats` —
множества по смыслу: запись, повторённая в одном из них, меняет digest продукта, не меняя того,
что он покрывает и доставляет, и схема её отвергает (`duplicate entries in <список>: <записи>`,
в `decision validate` — `contract.invalid`). Ref сравниваются целым текстом, а грамматика ref
даёт ему одно написание: две версии одного дашборда — два ref. Повтор в доставке отвергается с
verifier 114. Прежде повтор формата только сдвигал digest, а прогон компилировал каждую запись
`delivery.dashboards`, и payload дашборда, чей spec компилировался, запечатывались под одним ID
дважды — traceback с exit 1 без bundle ([spec](specs/repeated-delivery-entries.md)).

### 7.3 MetricContract

Минимальная переносимая часть:

- id, version, owner, lifecycle status;
- formula ref или typed numerator/denominator;
- grain, allowed dimensions и join paths;
- additivity и non-additive axes;
- event time, timezone и calendar;
- unit, precision, null/zero semantics;
- freshness и data-quality preconditions;
- classification/policy refs;
- physical budgets;
- lineage refs и verified asset refs.

Metric node canonical graph несёт `freshness`: `max_age` как объявлен,
preconditions отсортированы без повторов; это переместило native projection на version 2.
Metric node также несёт объявленные `join_paths` (отсортированы, одинаковые объявления
один раз; висячий endpoint — `gap.metric_join_dangling`, путь с несколькими cardinality —
`gap.metric_join_conflict`, оба block), что переместило native projection на version 3.

Порядок разрешения формулы: external governed reference → typed Auto_BI
expression → reviewed parameterized SQL. Raw SQL не становится дефолтом.

### 7.4 SemanticSnapshot и SemanticGap

`SemanticSource.snapshot(ref) -> SemanticSnapshot` возвращает:

- source kind/version/revision;
- canonical graph поддержанного subset;
- source digest и canonical digest;
- declared capabilities;
- список `SemanticGap(path, reason, severity, source_value_ref)`;
- physical/catalog/policy refs без секретов.

Source digest native-источника адресует байты `model.yaml` и каждого прочитанного
контракта под именем файла. Каталог под `metrics/` в него не входит: контракт,
перенесённый между подкаталогами, digest не меняет. Одноимённые файлы разных подкаталогов
хранятся под своим именем отсортированным списком digest'ов с повторами (verifier 110),
поэтому правка любого из них меняет snapshot и run id. Ref без повторяющихся имён
сохраняет прежний digest.

Граф держит узел на каждый загруженный контракт, и у одного metric id их может быть
несколько. Такой id — blocking `gap.metric_duplicate` по адресу `metrics.<id>` с версиями
всех его контрактов по возрастанию, с повторами; один гэп на id, после остальных гэпов и в
порядке id, где бы ни лежали файлы (verifier 111). Diff читает граф по id и берёт последний
узел, поиск метрики по id — первый; какой узел первый и какой последний, решают версия, затем
digest байтов (verifier 117; до того — порядок путей файлов)
([two contracts of one metric id](specs/repeated-metric-contracts.md)). Узлы остаются: pin
называет версии, которые держит snapshot.

Ни каталог файла, ни порядок листинга в snapshot не входят (verifier 117): файл, который
не загрузился, отвечает `gap.contract_invalid` в порядке имён файлов по code point, затем
digest байтов; загруженный контракт стоит в графе и отвечает своими гэпами в порядке
metric id, версии, затем digest байтов. Прежде порядок давал листинг — каталог раньше
имени, на Windows без регистра, — и контракт, перенесённый в другой подкаталог, или тот же
ref на другой ОС давали другой snapshot и run id: при прежних source и canonical digest, если
переставлялись только гэпы, и с другим canonical digest, если узлы одного id
([contract read order](specs/contract-read-order.md)). Validation report в run id называет
файл только в issue файла (issue продукта — его ref'ом), а с verifier 121 — местом validated
path среди переданных и именами под ним (`$1/notes/x.yaml`), не текстом пути. Каталог checkout
и написание путей не меняют report и run id при прочих равных, кроме двух случаев: `subject`
у `contract.invalid` без id хранит имя файла как передано, если передан сам файл; путь без
файловой identity учитывается снова, если его абсолютный текст отличается (`..`, регистр).
Порядок аргументов и повтор перед другим аргументом могут менять имена или порядок issues,
а с ними report и run id. Если issues не называют пути, перестановка тех же аргументов report
не меняет: refs продуктов и метрик отсортированы, правила продуктов идут по id
([validated path names](specs/validated-path-names.md)). Где issue файла есть, раскладка файлов
по validated каталогам по-прежнему даёт другой прогон. ОС — больше нет (verifier 118):
путь пишется через `/`, а то, что держит validated каталог, читается в порядке путей — имя
за именем, по code point с регистром. В report сначала идут ошибки обхода всех validated paths
в порядке аргументов, внутри одного — в порядке путей; затем ошибки чтения файлов в порядке
их отбора; затем правила продуктов по id. Прежде путь писал `str` с разделителем ОС, а порядок
давал `sorted`, на Windows без регистра: те же файлы по тем же относительным путям на
Windows и на POSIX давали другие issues и, у id из двух файлов, другой контракт прогона
([validation report paths](specs/validation-report-paths.md)).

Символическая ссылка под `metrics/` читается как её текст, а не как файл, на который она
ведёт (verifier 119): git коммитит ссылку текстом (mode `120000`), а checkout создаёт ссылку
при `core.symlinks=true` и пишет файл этого текста при `false`. Прочитанная насквозь, ссылка
давала одному коммиту два snapshot и два run id; теперь это файл её текста на любом checkout:
байты разбираются, как у любого контрактного файла, — путь вроде `gross_margin_pct.yaml` не
контракт, `gap.contract_invalid`. Snapshot один, пока текст, который отдаёт ссылка, — тот, что
закоммичен; run id один, пока совпадает и остальное, что читает прогон: `decision validate` и
verified assets читают ссылку насквозь. Жёсткая ссылка — ещё один файл тех же байтов, как копия, которую пишет checkout.
Путь контрактов и `model.yaml`, которые называет вызывающий, читаются сквозь ссылку, как
прежде ([metrics links](specs/metrics-links.md)).

Native `model.yaml` — первый source adapter. Текущий `dbt_import.py` остаётся
enrichment helper и не объявляется полноценным MetricFlow importer. Первый внешний
источник — формулы метрик из dbt `semantic_manifest.json`, которые resolver подставляет в
native snapshot; схему по-прежнему задаёт `model.yaml`, а `osi_document.json` источником
формул не служит ([ADR 0008](adr/0008-dbt-semantic-manifest-external-formulas.md)). Каждая
причина, по которой формула dbt остаётся `external_ref`, — строка
[инвентаря](specs/dbt-formula-inventory.md) с гэпом, severity и JSON-путём. Apache
Ossie (бывший OSI) используется через adapter, pinned на tag или commit;
неизвестные `custom_extensions` сохраняются для round-trip, но не получают
выдуманную внутреннюю семантику.

### 7.5 Verified Asset Repository

Verified asset содержит:

- canonical question и paraphrases;
- intent и metric refs;
- ожидаемое уточнение/refusal для negative cases;
- reference query plan **и — для позитивного asset'а — сам reviewed `reference_query`**;
- expected canonical result или invariants;
- tolerance, действующие semantic versions и risk tier;
- reviewer, rationale и review timestamp.

`reference_query` — это `{engine, sql}`, и он существует ради одной вещи: гейт не
исполняет запрос asset'а (§8.2 шаг 8 берёт числа из порта), поэтому digest reviewed-запроса
— единственное, с чем можно сравнить attestation кандидатного числа (§8.4). Адрес считается
по RFC 8785 от `{"engine": …, "sql": …}` — не только от текста: одна и та же строка на двух
движках значит разное, а внешний capture-runner обязан уметь получить тот же digest из тех
же двух строк. SQL проходит SELECT-only guard **на границе контракта**, при загрузке asset'а:
verified asset с `INSERT` — сломанный reviewed-артефакт, и инвариант 7 не становится
необязательным оттого, что этот SQL ещё никто не выполнял. Движок обязан быть известен
(`is_known_engine`): `sqlglot_dialect` подставляет v1-движок незнакомому имени, и охрана
PostgreSQL-текста ClickHouse-грамматикой либо отвергла бы валидный SQL, либо — хуже —
пропустила бы как SELECT то, что не разобрала.
Любая ошибка непосредственно вызова парсера sqlglot, включая `TokenError`, `AttributeError`,
`ValueError`, `IndexError` и `RecursionError`, становится `SQLGuardError`: класс и место,
числовые координаты при наличии, без SQL и текста исключения. Ошибки обработки AST вне
вызова парсера остаются ошибками кода. Для невалидного `raw_sql` это `bi.spec_invalid`
(block) и bundle; impact сохраняет `chart.opaque_sql`
([spec](specs/bi-contract-validation.md), `tests/test_sql_guard_parser_refusal.py`,
`tests/test_entry_sql.py`).

Reviewed-запрос — якорь provenance-цепочки (§8.4.1), и стоит он ровно столько, сколько
стоит его привязка к governed-модели: запрос по `dm.sales_daily_v2` даёт attested число,
которое сходится с ожидаемым и посчитано по витрине, которой никто не управляет. Поэтому
`assets.invalidated` (шаг 5) сверяет reviewed-запрос с кандидатным snapshot'ом на двух
уровнях:

| Что читает запрос | Чего нет в snapshot'е | Код |
|---|---|---|
| таблица | витрина не объявлена | `asset.query_ungoverned` (review) |
| колонка governed-витрины | поле не объявлено | `asset.query_ungoverned_field` (review) |
| — | часть колонок не разрешается | `asset.query_fields_unchecked` (advisory) |

Ref пинит версию, для которой asset был reviewed (§7.1). Гейт резолвит каждую
запись `metric_refs` каждого выбранного asset в candidate snapshot; повтор ref
грейдится один раз на первом месте.

| Что держит candidate для метрики | Код |
|---|---|
| ровно один контракт на другой версии | `asset.metric_ref_version_mismatch` (block) |
| несколько контрактов, независимо от версий | `asset.metric_ref_ambiguous` (block) |
| ни одного контракта | `asset.metric_ref_absent` (block) |

Версия, сдвинувшаяся без изменения определения (`metric.version_changed`, advisory
в diff), поэтому блокирует выпуск, пока asset не перепинят. Asset, перепиненный
вместе с candidate, проходит: ровно один контракт на запинненной версии сохраняет clean.
Несколько контрактов одного id native candidate держит только вместе с blocking
`gap.metric_duplicate`, и тогда шаг 5 не запускается (§8.2): `asset.metric_ref_ambiguous`
даёт `VerifiedAssetRepository.resolve_metric_pins` для snapshot, переданного ему напрямую,
а гейт этой находки не выносит.

Оба уровня нужны: governance на уровне витрины говорит, что число «про эти витрины», а
метрика определена над **полями**, и запрос по governed-витрине, читающий необъявленную
колонку, считает число частично из данных, о которых модель ничего не говорит. Колонка
приписывается таблице **только там, где выбора не оставляет ни SQL, ни модель**:
квалифицированная — разрешается наружу по цепочке scope'ов, как её разрешает язык;
неквалифицированная — когда у её scope ровно один источник, а если источников несколько,
то когда ровно один из них объявляет это имя. Источники, которые scope предлагает, — те,
что он **читает**: таблицы, derived table, LATERAL и CTE, которые его FROM/JOIN называет.
CTE, которого FROM/JOIN этого scope'а не именует, колонок ему не предлагает: движок
разрешает имя только по тому, что scope читает. Второй шаг — не догадка: движок этот SQL
принял, значит имя разрешилось ровно в один источник scope'а, и если модель оставляет
единственного кандидата, прочитать его — значит прочитать запрос. Вывод требует, чтобы
scope был виден целиком: неуправляемая витрина, **читаемый** CTE или подзапрос рядом держат
колонки, о которых snapshot не знает, и тогда имя не трогают.

Внутри подзапроса, который может читать охватывающий запрос, неквалифицированное имя
разрешается на самом внутреннем уровне, у которого есть колонка, поэтому один локальный
источник его не решает: модель приписывает имя только когда его объявляет локальный
governed-источник, иначе оставляет непроверенным — отличить внешнюю колонку от необъявленной
локальной она не может, а назвать её необъявленной колонкой локальной таблицы значило бы
отвергнуть валидный reviewed SQL. Тело LATERAL читает FROM-элементы, написанные перед ним,
на каждом уровне до стены derived table или CTE, которая окружающее не читает; sqlglot
вешает их на UDTF-scope, а тело может сидеть ниже — set operation или вложенный LATERAL.
Эти дошедшие источники — кандидаты рядом с ближайшими, а не упорядоченные по уровню: имя,
которое объявляют несколько уровней, остаётся непроверенным, а не приписывается ближайшему.

Если имя объявляют два governed-источника — два источника, пусть даже это одна таблица,
приджойненная к себе, — выбор остаётся тем же, что был бы у движка, и приписать `category`
одной из двух таблиц join'а значило бы догадываться, а гейт, догадывающийся о governance,
перестаёт быть evidence (инвариант 6). Поэтому неразрешимое **называется**, а не пропускается:
`asset.query_fields_unchecked` (advisory) разбирает остаток по причинам — имя, объявленное
несколькими источниками, в том числе на двух LATERAL-уровнях; имя, чей scope модель не видит
насквозь; квалификатор, которого не объявляет ни один охватывающий scope; scope без
собственных источников; имя, которое могло быть прочитано из охватывающего запроса, потому
что ни один локальный источник его не объявляет и проверка имя наружу не ведёт, — и отдельно
сообщает про `SELECT *`, у которого состав колонок зависит от физической таблицы, а не от
текста запроса — частичная проверка не должна читаться как чистая. На ClickHouse
звезда, читающая колонки, оставляет причину `it selects *` только в достижимой
части SQL: named CTE и scalar `WITH` следуют общему с chart impact обходу гейтов
CTE. Имена объявлений и ссылок сопоставляются с точным регистром ClickHouse:
внутреннее `a` не затеняет внешнее `A`, а чтение `a` не открывает соседнее `A`.
Квотированное и неквотированное имя с одинаковым написанием совпадают.
Звезда в непрочитанном объявлении этой причины не создаёт; живой вложенный
`SELECT *` и `IN <table>` сохраняют её, а обычный `COUNT(*)` считает строки.
Общий extractor сохраняет whole-AST `ColumnReads.starred`; уточнение применяется
только при governance ClickHouse. Именованные чтения и находки неизвестных
таблиц/полей сохраняют прежнюю область, PostgreSQL-звёзды остаются whole-AST.
ClickHouse `COLUMNS('regex')` тоже оставляет advisory: этот селектор выбирает физические колонки,
полный набор которых reviewed SQL не перечисляет. Регулярное выражение не раскрывается
по известным snapshot-полям, поэтому рядом с селектором обычные именованные чтения
грейдятся самостоятельно. Governance учитывает селектор только в достижимой части SQL,
по общему с chart impact обходу гейтов CTE: непрочитанная named CTE или scalar `WITH`
не создаёт причину `COLUMNS(...)`, а открытая ссылка сохраняет её. Общий extractor
сохраняет whole-AST `ColumnReads.column_selectors`; регулярное выражение не раскрывается.
`JOIN … USING` на ClickHouse и PostgreSQL-семействе также оставляет advisory
с именами ключей: SQL не приписывает общий ключ одной таблице. На ClickHouse
governance собирает точный набор ключей достижимых JOIN по общему с chart impact
обходу гейтов CTE: непрочитанные named CTE и scalar `WITH` ключей не добавляют.
Если рядом есть живой JOIN, в причине остаются только его ключи. Общий extractor
сохраняет whole-AST `ColumnReads.join_using_keys`, PostgreSQL — прежнюю whole-AST
область. Явные соседние колонки грейдятся отдельно.
PostgreSQL `NATURAL JOIN` оставляет advisory без догадки о ключах:
они выбираются по совпадающим именам выходных колонок источников и могут зависеть
от физической схемы. Явные соседние колонки грейдятся отдельно; остаток ищется во
всём AST, включая вложенный JOIN. PostgreSQL-алиас именованной таблицы или
скобочного `JOIN` со списком выходных имён оставляет `asset.query_fields_unchecked`
для ссылок на эти имена: физический ordinal lineage нельзя доказать по snapshot.
Для именованной таблицы поля вне списка проверяются обычным правилом; локальный
выход `GROUP BY` во вложенном LATERAL и выход SELECT в `ORDER BY` имеют свои
приоритеты. Остаток считается **по ссылкам, а не по именам**:
одно `category`, которое модель разрешила, ничего не говорит о
`z.category` в двух словах от него. Голое имя, которого не объявляет ни один governed-
источник, который его scope читает, попадает в `asset.query_ungoverned_field` вместе с
перечнем этих источников — но не тогда, когда scope может читать охватывающий запрос и
локальный источник имя не объявляет: это остаток, а не review. На ClickHouse видимый
алиас — не чтение колонки: SELECT-алиас виден на уровне запроса (другие выражения
SELECT, WHERE, PREWHERE, GROUP BY, HAVING, ORDER BY, LIMIT BY) и не виден в
подзапросе; `WITH <expr> AS alias` и `WITH (SELECT …) AS alias` видны в объявившем
запросе и во всех подзапросах и ветках UNION ниже. Ссылка на expression-form WITH
читает колонки из `<expr>` так, будто они написаны в referencing scope; запрос,
вложенный в `<expr>`, грейдится как тот же подзапрос на месте ссылки (свой FROM,
голые имена enclosed к referencing scope); внутри определения query-level алиаса X
WITH-выражение, прочитанное насквозь из него, включено, и X там — колонка;
query-level алиас на цикле через query-level или WITH-определения читается как колонка
где бы на него ни сослались; WITH-ссылка, замыкающая цикл на пути раскрытия, —
колонка, определения по пути всё равно читаются; сквозное чтение ограничено
глубиной и бюджетом раскрытий, ссылка за ними — unattributed под своим именем,
обрезанное раскрытие не мемоизируется; алиас, на который
никто не ссылается, ничего не читает;
`WITH (SELECT …) AS a` держит свой scope и FROM. На ClickHouse `x IN <table>`
читается как `x IN (SELECT * FROM <table>)`. В PostgreSQL-семействе целое имя
`GROUP BY` сначала ищется среди локальных FROM-колонок, затем среди выходных
столбцов SELECT и лишь затем во внешнем запросе: при отсутствии объявления в
governed-источниках выходной вариант оставляет advisory, а не ложное поле таблицы.
Целое голое имя в `ORDER BY` и `DISTINCT ON` PostgreSQL-семейства сначала
разрешается через выходной столбец SELECT с PostgreSQL-сворачиванием регистра;
внутри выражения то же имя остаётся чтением input-колонки. `ORDER BY` у
`UNION`/`INTERSECT`/`EXCEPT` разрешает целое имя через выход левой ветки.
Унарный `+` делает имя input-выражением и не даёт имени неалиасированной проекции;
`ORDER BY` после скобочного запроса принадлежит его телу, а `(column)` сохраняет
выходное имя колонки.
Прямые PostgreSQL `COUNT(...)`, `SUM(...)`, `AVG(...)`, `MIN(...)` и `MAX(...)`
без явного alias, в том числе в скобках, дают одноимённые неявные выходы для
`ORDER BY`/`DISTINCT ON` и левой ветки set operation; унарный `+` их убирает,
а `AS` заменяет. Квотированное имя функции сохраняет регистр: `"Avg"(...)`
даёт выход `Avg`, и `ORDER BY avg` читает input-колонку.
Те же пять агрегатов сохраняют имя выхода с `FILTER (WHERE …)`; поля аргумента
и предиката остаются чтениями.
Оконный вызов тех же агрегатов с `OVER`, в том числе с `FILTER` внутри, также
сохраняет имя выхода; аргументы, предикат, `PARTITION BY` и внутренний
`ORDER BY` продолжают читаться как входные выражения.
PostgreSQL `ROW_NUMBER() OVER (…)` без alias даёт выход `row_number` для тех
же правил сортировки; явный `AS` заменяет его, унарный `+` убирает, а поля
`PARTITION BY` и внутреннего `ORDER BY` остаются входными чтениями.
Квотированное имя функции сохраняет регистр выхода.
Настоящие `CAST(expr AS type)` и `expr::type`, в том числе вложенные,
сохраняют уже известное сильное имя колонки, этих пяти агрегатов или оконного
`ROW_NUMBER`. Чтения аргумента и оконных выражений сохраняются; `AS` заменяет
имя, унарный `+` убирает. Имя типа для слабого выражения не выводится.
Вызовы функций, нормализованные sqlglot в `Cast`, не наследуют имя аргумента;
на них обход cast прекращается. Новые имена функций не выводятся.
`GROUP BY` не использует агрегатный выход как альтернативу input-колонке.
На границе контракта корневой PostgreSQL `(SELECT …)` или скобочный set operation
разворачивается для guard и scope-чтения вместе с внешними `ORDER BY`, `LIMIT`,
`OFFSET`; повторный или неподдержанный модификатор оставляет отказ. Корневые
`INTERSECT`/`EXCEPT` без скобок принимаются также на ClickHouse; обе ветки проходят
governance и SELECT-only guard. Корневой `VALUES` и скобочный корень ClickHouse
остаются отказом. `SELECT INTO` отклоняется как запись; подзапрос в общем
`LIMIT`/`OFFSET` set operation сохраняет свои field reads.
Оконные, `WITHIN GROUP` и агрегатные сортировки сохраняют чтение input-колонок.
Inline-алиас в любой клаузе своего уровня и ARRAY JOIN-алиас видны на этом
уровне, их определения грейдятся на месте, а в подзапрос они не видны.
Скобочный элемент ClickHouse `ARRAY JOIN (e AS t)` читает `e` и объявляет `t`;
в `ARRAY JOIN (e AS t) AS a` внешний `a` заменяет внутренний алиас, а настоящий
`ARRAY JOIN (SELECT …) AS a` сохраняет область подзапроса.
Имя, объявленное и WITH-, и SELECT-алиасом на одном уровне, читается как колонка
(`WITH revenue AS X, X * 2 AS w
SELECT w AS X` даёт `asset.query_ungoverned_field` на `dm.sales_daily.X`, F-T-13-17).
Видимый scalar WITH-, SELECT-, inline- или ARRAY JOIN-алиас справа от `IN` выигрывает у одноимённой
именованной CTE, и табличная форма молчит там, где `IN (SELECT * FROM x)` открыл бы CTE
(F-T-14-3). FROM-алиас справа от `IN` читается как таблица этого имени, как и в
подзапросной форме (`FROM dm.sales_daily AS rev WHERE region IN rev` даёт
`asset.query_ungoverned` на `rev`, F-T-14-1). Первые два требуют одного имени,
объявленного дважды, — ClickHouse такой statement, скорее всего, отвергает; третий
пере-сообщает таблицу, которой ни у кого нет, и не прячет чтения. Колонка
неуправляемой витрины отдельной находкой не становится: витрину и надо чинить, а один
факт, оценённый дважды, весит вдвое.

Регистр читается по движку asset'а: ClickHouse различает `Sales_Daily` и `sales_daily`,
PostgreSQL-семейство складывает к нижнему регистру **неквотированный** идентификатор, — а
квотированное имя сравнивается точно на любом движке, потому что `"Sales_Daily"` на
PostgreSQL это таблица, которой `sales_daily` не является. Неквалифицированное имя таблицы
(`FROM sales_daily` при governed `dm.sales_daily`) тоже попадает в находку: в какой схеме
его разрешит сессия — настройка, которой у гейта нет.

Исключение CTE из физического списка таблиц и из denylist SQL guard на ClickHouse
также требует точного регистра: `WITH A AS (SELECT 1) SELECT count(*) FROM a`
читает физическую `a` и оставляет `asset.query_ungoverned` (review), если её нет в
snapshot. Точно совпадающее имя, квотированное или нет, сохраняет исключение CTE;
таблица с database/catalog-префиксом остаётся физической. На любом dialect исключение
также требует, чтобы query-владелец объявления CTE был предком конкретной ссылки.
Вложенная CTE в `SELECT count(*) FROM a WHERE EXISTS
(WITH a AS (SELECT 1) SELECT 1 FROM a)` не скрывает физическую внешнюю `a`;
объявление в соседней ветке `UNION` также не распространяет исключение.
Внешний `WITH` сохраняет исключение во вложенных запросах и обеих ветках своей
set operation. Whole-AST область извлечения, включая непрочитанные CTE, правила
сравнения имён CTE PostgreSQL, порядок объявлений одного `WITH`, self-reference,
рекурсия и классификация scalar `WITH` не меняются. Это проверка принадлежности
объявления, а не полный CTE resolver.

Production interaction попадает только в redacted review queue. Benchmark или
expected result никогда автоматически не добавляется в LLM context.

### 7.6 DecisionRun, статусы и verdict

Operational lifecycle:

```text
created -> running -> completed
                  \-> failed
                  \-> cancelled   # post-MVP cooperative cancellation
```

Gate verdict вычисляется независимо:

```text
pass | pass_with_advisory | needs_review | block
```

`completed + block` — нормальный результат проверки, не системная ошибка.

`failed` означает, что gate не смог вынести полный verdict из-за runtime fault.

Idempotency key для one-shot verify (`release_gate.idempotency_key`) строится из
digest product spec, canonical digests base и candidate snapshots, policy version, execution
environment, evidence-signing identity (`unsigned` либо algorithm + `key_id`), verifier
version и content address каждого статического входа, который гейт получает целиком:
validation report, validated-контракты метрик, оба snapshot (граф, gaps, digest и описание
прочитанного источника), candidate model, dashboard specs и verified assets
([run identity](specs/run-identity.md)). Два прогона, различающиеся любым из этих входов,
получают разные `run_id`, дошло отличие до какой-либо проверки или нет; порядок, в котором
переданы контракты, specs и assets, ключ не двигает. Повтор может переиспользовать только
полный terminal bundle с тем же ключом; ротация signing key создаёт другой `run_id`.

Content address статического входа — digest его точного текста, который пишется только
для ключа: объект по отсортированным ключам, целое и float в шестнадцатеричной записи,
строка как ASCII-литерал, читаемый обратно в ту же последовательность code points.
Каноническая форма evidence (RFC 8785) отказывает float, целому за пределом ±(2^53−1) и
одиночному суррогату, а гейт завершает прогоны с такими значениями (например, блокирует
невалидный dashboard spec с фильтром `.nan`), поэтому вывод ключа не добавляет прогону
новой точки отказа и не сливает целое с равным ему float, а символ вне BMP — с парой
суррогатов, которой его записал бы JSON. В bundle этот текст и его digests не попадают.

Того, что снималось **в момент** прогона — показаний движка (§8.2 шаг 7), записанных
результатов кандидата (§8.4) и времени прогона `created_at`, — в ключе нет: это наблюдения
момента, и ключ по ним сделал бы новым каждый прогон. Следствие принято сознательно: два
прогона, различающиеся только записанным результатом, делят `run_id` при разных вердиктах.
Поэтому `BundleWriter.write` отказывается писать **другой** bundle под уже запечатанным
`run_id` (`EvidenceConflictError`; наружу — usage-ошибка, exit 2) — и отказывается до записи
первого байта; идентичная перезапись остаётся no-op. Прогону с другими наблюдениями — свой
каталог evidence; прогон с другим статическим входом пишется в тот же каталог под своим
`run_id`.

`VERIFIER_VERSION` поднимается, когда сегодняшний гейт способен вынести из тех же входов
другой вердикт или сформировать другой evidence artifact (тогда его bundle нельзя
переиспользовать под прежним ключом);
`CHECK_VERSION` — когда меняется смысл отдельной проверки, чтобы прежний `CheckResult` не
читался как гранёный сегодняшним правилом. Добавление **новой** проверки — не такой случай:
ни один прежний `CheckResult` ею не переоценивается, а от чтения bundle без неё как полной
верификации защищает как раз verifier version. Текущие значения:
`VERIFIER_VERSION=141`, `CHECK_VERSION=87`.

`reports/summary.md` отдельно называет `other_product_issues` из `contracts.validate`,
с source/code/reported severity/subject/message и явным пояснением, что они не влияют
на verdict текущего продукта. При пустом списке раздел отсутствует; grading и payload
прежние. Свободные поля нового раздела выводятся буквальным Markdown-текстом.

Заголовок Environment и весь detail проверки `results.provenance` во всех разделах
summary выводятся буквально: Markdown-пунктуация экранируется, управляющие символы
показываются явно. Это сохраняет имя среды данными, включая среду из attestation.
Исходные findings, claims и JSON payload не экранируются; прочие свободные поля
summary этим правилом не охвачены. Экранирование меняет также обычную пунктуацию
provenance detail; новые run IDs учитывают verifier version, исторические bundles прежние.

### 7.7 CheckResult, Claim и EvidenceBundle

Каждая проверка возвращает typed `CheckResult`:

```text
check_id · check_version · category · subject_refs
status(pass/advisory/review/block/error)
summary_code · evidence_refs · started_at · duration_ms
```

Человекочитаемый текст не является кодом результата. `summary_code` стабилен и
подходит для CI, локализация формируется отдельно.

`Claim` содержит `claim_type`, structured value, unit, comparison semantics,
support/caveats и непустой список evidence refs. Bundle assembler проверяет
существование refs и запрещает certified output при dangling reference.

## 8. Analytics Release & Evidence Gate

### 8.1 Вход и выход

Вход:

- base/candidate semantic refs;
- decision product refs или dashboard specs;
- VQR selection;
- DWH/BI environment refs;
- verification policy и actor context.

Выход:

- operational status + gate verdict;
- список affected metrics/questions/charts/products/owners;
- structured check results;
- JSON evidence bundle;
- derived Markdown summary;
- стабильный process exit code.

Общий синхронный use case `verify` подавляет логгер `sqlglot` от загрузки входов до
завершения bundle и восстанавливает его состояние даже при ошибке. Это одна граница для
CLI, Action и MCP (`tests/test_entry_sql.py`). Локальный CLI сохраняет `.env`; режим
`AUTO_BI_NO_ENV_FILE=1` исключает файл до создания настроек. Action принудительно включает
его для каждой дочерней команды. Внешний `uv run --no-env-file` исключает предварительную
загрузку dotenv самим uv, даже при `UV_ENV_FILE` из workflow или runner; версию uv Action
берёт из `.uv-version` своего репозитория
([spec](specs/pull-request-comment.md), `tests/test_entry_settings.py`,
`tests/test_action_metadata.py`).

### 8.2 Последовательность

```mermaid
sequenceDiagram
    participant CLI
    participant Gate
    participant Semantic
    participant SQL
    participant DWH
    participant BI as BI contract compiler
    participant Evidence

    CLI->>Gate: verify(base, candidate, products, policy)
    Gate->>Semantic: immutable snapshots + gaps
    Semantic-->>Gate: canonical graphs + digests
    Gate->>Gate: semantic diff + impact graph
    Gate->>SQL: compile base/candidate queries
    SQL->>DWH: guard + explain + bounded/full execute
    DWH-->>Gate: typed results + plan evidence
    Gate->>Gate: result + physical reconciliation
    Gate->>BI: pure target contract compile
    BI-->>Gate: capability/degradation contracts
    Gate->>Evidence: checks + refs + artifacts
    Evidence-->>CLI: bundle + report + verdict
```

Gate выполняет шаги в фиксированном порядке:

1. validate входных contracts;
2. load и freeze semantic snapshots;
3. reject blocking semantic gaps;
4. построить semantic diff и impact graph;
5. инвалидировать затронутые verified assets;
6. compile base/candidate SQL;
7. выполнить security, access, freshness, physical и cost checks;
8. reconcile полные typed results;
9. валидировать поставляемые specs против candidate-модели и compile Superset/DataLens contracts без remote mutation;
10. собрать и повторно провалидировать evidence bundle.

Реализовано в `verification/release_gate.py`. Что важно в реализации:

- Шаг 1: validation резолвит pins по контрактам validated paths; гейт также
  резолвит каждый metric pin продукта в candidate snapshot — ровно один контракт
  метрики на запинненной версии. Другая версия, несколько контрактов или отсутствие
  блокируют `contracts.validate`: `metric_ref.candidate_version_mismatch`,
  `metric_ref.candidate_ambiguous`, `metric_ref.candidate_absent`. Base не грейдится
  и читается для одного вопроса — держит ли он validated definition.
  Если метрики нет в snapshot с `gap.contract_invalid`, pin назван не сравнившимся,
  а не отсутствующим: контракт мог не загрузиться, и `semantic.gaps` уже блокирует
  прогон. Payload сохраняет issues validation report и добавляет `candidate_pins`
  в объявленном продуктом порядке. Для pin, который резолвится по версии, гейт
  сравнивает validated-контракт с определением candidate по изменениям, которые
  называет semantic diff (§8.3). Отличие от validated definition, которую держит
  base, — изменение под review; оно остаётся у `semantic.diff` и `impact.products`.
  Иначе pin получает `content_mismatch` с `metric_ref.candidate_content_mismatch`:
  block, если diff классифицирует хотя бы одно отличие как review или block,
  advisory, если все отличия advisory. Его запись `candidate_pins` несёт
  `differences`. На три validation rules, читающие контракт метрики, — dimensions,
  status и governing policies — гейт отвечает второй раз: на определении candidate
  каждого pin, содержимое которого сравнивается. Ответ, которого правила не дают
  на validated definition, — rule issue с кодом правила и `candidate_` после точки:
  `dimension.candidate_not_allowed` и `metric.candidate_retired` — block,
  `metric.candidate_draft` и `policy.candidate_mismatch` — review,
  `metric.candidate_deprecated` — advisory. Severity, subject и source — как у
  правила, message начинается с `in the candidate snapshot, `. Rule issue не зависит
  от того, держит ли base validated definition: diff взвешивает изменение, правила —
  определение, на которое опирается продукт. Rule issues стоят после pin issues,
  detail называет их коды по каждому pin; `candidate_pins` и число совпавших pins
  не меняются. Validation report по-прежнему описывает копию из validated paths.
  Report один на все validated paths и отвечает за каждый найденный там продукт, а
  прогон верифицирует один. Validation rules отвечают по одному продукту и пишут его
  ref в `source` каждого своего issue, поэтому issue, чей `source` — другой продукт из
  `products` report, о верифицируемом продукте ничего не говорит: шаг его не грейдит и
  запечатывает отдельно, в `other_product_issues`, а detail считает такие issues и их
  продукты (`, <x> issue(s) of <y> other product(s) not graded`). Issues загрузки
  файла — `contract.unreadable`, `contract.unknown_kind`, `contract.invalid`,
  `contract.duplicate_id` — несут путь файла и грейдятся на прогоне каждого продукта:
  что держал бы непрочитанный файл, неизвестно. Report, который не называет
  верифицируемый продукт, составлен не для него и грейдится целиком. За пути целиком
  по-прежнему отвечает `decision validate`: его verdict и exit code следуют issues
  всех продуктов ([the validation issues a run grades](specs/validation-issue-scope.md)).
  Pins verified assets (`metric_refs`) резолвит шаг 5 (`assets.invalidated`), а не
  этот шаг.
  Два контракта одного metric id — blocking `gap.metric_duplicate` snapshot'а, какую бы
  метрику они ни определяли, и шаги, которые не запускаются при непрочитанном контракте,
  не запускаются и здесь (ниже, «Reject blocking semantic gaps»). Pin продукта на такой id в candidate этот шаг
  по-прежнему называет `metric_ref.candidate_ambiguous`.
- Шаг 6 реализован в `verification/sql_contract.py` — reference query метрики: её
  определение на её же grain, без окна, фильтра и top-N (это принадлежит продукту и
  прогону, не метрике). Граница узкая намеренно: typed aggregate компилируется
  (`SUM(col)` по сгруппированной витрине значит одно и то же в обоих движках).
  Сериализация AST общая с chart/source SQL: `sql_render.py`. Идентификаторы
  ClickHouse удваивают обратную косую черту до обработки кавычек; строки PostgreSQL
  с обратной косой чертой получают `E'…'` с удвоением её и одинарной кавычки.
  Через тот же модуль проходят имена в SQL-фрагментах Superset и внешнем SELECT
  масштабирования DataLens. SQL закреплены 1416 SHA-256 значениями: набор
  chart/source/reference/adapter и golden fixtures на двух диалектах
  с кавычками, backtick, LF, TAB и Unicode без обратной косой черты
  (`tests/test_generated_sql_escaping.py`, `tests/fixtures/generated_sql_sha256.json`).
  Отказ renderer становится advisory `sql.compile_refused` с ref метрики и
  экранированным текстом причины; её запрос отсутствует, остальные компилируются.
  Бюджетированная метрика без запроса сохраняет plan question с пустыми dialect и SQL
  (`tests/test_sql_compile_refusal.py`).
  Governed ratio компилируется **на двух семействах движков, чьё десятичное деление
  проверено на живом движке**, и на каждом — своей формой; вывести одну из другой нельзя,
  поэтому незнакомый семье движок получает названный гэп (`sql.ratio_unverified`), а не
  SQL, за который гейт не может ручаться. Движок читается по имени (`is_known_engine`), а
  не по диалекту: `sqlglot_dialect` подставляет v1-движок незнакомому имени — допущение,
  честное для `SUM(col)` и никакое для формы из engine-specific синтаксиса.
  **ClickHouse** (проверено на 24.8.14.39) — `divideDecimal(num, den, precision)`:
  десятичное деление зависит от движка (ClickHouse сохраняет масштаб делимого на
  `Decimal / Decimal`, и chart-путь отвечает на это приведением к Float64 —
  display-решение, которое governed-метрика с объявленной precision наследовать не
  должна), а `divideDecimal` делит точно и усекает к нулю на объявленной precision, каким
  бы ни был масштаб слагаемых; он читает значения знаменателя ПОД NULL-маской, поэтому
  `NULLIF(den, 0)` сам по себе всё равно даёт `ILLEGAL_DIVISION` — ноль подменяется внутри
  вызова, а строка занулевается охраной снаружи; аргументы обязаны быть Decimal, поэтому
  счётные и целочисленные термы приводятся. **PostgreSQL-семейство** (проверено на
  PostgreSQL 14.24 — реализации `numeric`, которую наследуют Greenplum и Greengage; живого
  Greengage-стенда не было) — `TRUNC(num * 1.000000 / NULLIF(den, 0), precision)`:
  `numeric`-деление точно, но его масштаб выбирается по операндам под ~16 значащих цифр,
  поэтому на большом частном `TRUNC(a / b, p)` дописал бы нули, которых деление не считало;
  умножение делимого на точную единицу с объявленным числом знаков поднимает масштаб, не
  трогая значение (приведение к `numeric(_, p)` округлило бы), а при precision 0 множитель
  всё равно десятичный, иначе `/` над целочисленными термами усечёт раньше `TRUNC`. Здесь
  `/` уважает NULL-маску, поэтому охраны вокруг деления не нужно, а `TRUNC` усекает к нулю
  — как `divideDecimal`, так что одно governed-число читается одинаково на обоих движках. Терм, чей
  агрегат не даёт точного десятичного числа (AVG, Float-колонка), — `sql.ratio_inexact_term`;
  колонка, которой нет в модели, — `sql.term_undeclared`.
  External/reviewed-SQL формула — чужое определение и не пере-выводится.
  Все находки шага advisory: почему метрика поехала, уже оценили diff и impact, и
  вторая оценка дала бы одному изменению два веса в вердикте. Агрегат берётся из
  `agent/sqlgen.aggregate_expr` — той же функции, что и chart-путь.
- Шаг 7 реализован целиком и разделён на чистый слой
  `verification/environment.py` (какие вопросы задать движку, как выглядит ответ и что он
  значит), catalog/plan IO `verification/environment_probe.py` поверх того же read-only
  `RunQuery`, что и интроспекция с advisor, и bounded exact-query IO
  `verification/runtime_probe.py` для runtime cost. Гейт оценивает факты, а не держит
  соединение, и те же факты ложатся в bundle. Вопрос шага 7 — пара (витрина, event-time
  колонка): каждое чтение записывает свою колонку времени, и каждая проверка оценивает
  вопрос только по его чтению. Чтение без однозначной атрибуции —
  `access.reading_unattributed` (review), а не догадка по порядку.
  `dwh.access`: роль умеет только читать (иначе
  **block** — инвариант 3) и
  каждая витрина скоупа есть и читается (иначе block). `dwh.freshness`: возраст самой свежей
  строки против `freshness_max_age` продукта, измеренный от `created_at` прогона, — протухший
  источник **review**. Это время проба пишет в одной из трёх форм: день, часы без зоны
  (PostgreSQL `timestamp`) или UTC-момент формы `Timestamp` — мгновение одним текстом, в какой
  бы зоне его ни вернул драйвер. Проверка узнаёт форму по виду и календарю, любой другой текст —
  `freshness.unreadable_event_time` (review). День и часы без зоны читаются в единственной
  зоне, которую метрики объявляют для колонки (день — как его 00:00 там), и detail называет
  прочитанный момент; нет одной зоны — `freshness.event_time_zone_unknown`, момент позже
  `created_at` — `freshness.event_time_ahead`, оба review
  ([event-time readings](specs/event-time-readings.md)).
  Чистая сводка свежести сообщает число сравнённых вопросов
  (витрина, колонка времени) относительно всего скоупа и полноту покрытия.
  Неатрибутированные, отсутствующие, нечитаемые и закрытые deny-all row security
  вопросы не считаются сравнёнными; положительный вывод относится только к
  сравнённым возрастам. При отсутствии вопросов, допустимых для датировки,
  чистый код — `freshness.not_run`, detail сообщает, что возраст не сравнивался,
  а проверка появляется в `What was not done`. В частности, `exists=False` не
  допускает датировку даже при `readable=True`. Частичное ненулевое покрытие
  сохраняет `freshness.fresh`; findings, status и verdict прежние.
  `dwh.physical`: держит ли движок то, что заявляет кандидатная модель —
  отсутствующая колонка метрики **block**, разъехавшийся тип **review** (точная форма ratio
  из шага 6 выведена из объявленного типа), разъехавшаяся раскладка **review**; сравнивается
  только то, что модель утверждает, и только там, где движок ответил (PG-семейство не отдаёт
  distribution/partition без Greenplum-каталогов, и молчание не читается как несовпадение).
  Чистая сводка `dwh.physical` сообщает число реально сравненных типов колонок и
  заявленных свойств layout относительно всех деклараций скоупа. Счёт ведётся по
  вопросам (витрина, колонка времени); учитываются только однозначно атрибутированные
  существующие читаемые витрины и сообщённые значения. Неполное покрытие и отсутствие
  сравнений названы явно: молчание не подтверждает соответствие. При нуле сравнений
  чистый код — `physical.not_run`, и проверка попадает в `What was not done`. Читаемая
  витрина, на вопрос о колонках которой движок ответил отказом, — `physical.not_observed`
  (review, D2): отказ каталога — не сравнение.
  Хотя бы один сравнённый объявленный тип или поле layout сохраняет
  `physical.as_declared`, включая неполное покрытие. Пустое сообщённое значение
  layout считается ответом на непустую декларацию; deny-all row security не мешает
  сравнению каталога. Findings сохраняют приоритет; status, verdict и detail прежние.
  **Проверка записи никогда не делается записью**: на ClickHouse решает
  профиль (`readonly=1` отказывает даже при `GRANT INSERT ON *.*` из `users.xml`).
  Отказ или частичный ответ `system.enabled_roles` не равен пустому списку ролей:
  missing/NULL/пустое имя оставляет principals неполными; известные имена сохраняются
  точно в grants query. `readonly=1/2` сохраняет read-only, известный write grant —
  writable evidence; иначе неполные роли блокируют доступ и exact runtime SQL.
  Строка собственных grants сессии без `access_type` (missing key, NULL или пустое
  значение) тоже не ответ: ClickHouse 24.8.14.39 типизирует колонку как не-nullable
  `Enum16` (вживую), поэтому такая строка означает, что ответ доставлен не целиком.
  `readonly=1/2`, доказанный write grant и неполные enabled roles сохраняют evidence;
  иначе доступ и exact runtime SQL блокируются, reach-вопросы не отправляются.
  Column reach неизвестен при любом `readonly`: `column_reads=null`,
  `security.not_observed`.
  Canonical `ALTER`/`CREATE`/`DROP` совпадают также по продолжению через пробел,
  включая `ALTER UPDATE`, `ALTER DELETE`, `CREATE TABLE`, `DROP TABLE`; exact `ALL`
  включает права записи. Evidence сохраняет названия grants; профиль readonly=1/2
  и partial-revoke правила прежние. Это классификация verb families, не копия всей
  privilege hierarchy; `SHOW CREATE`, `ALTERED`, `SYSTEM DROP ...` не совпадают.
  Роль, выданная пользователю, но не включённая, отсутствует в
  `system.enabled_roles`, поэтому после чистых собственных grants идут ещё два
  вопроса: `system.role_grants` — какие роли сессия может включить (строка с
  `user_name` — роль, выданная пользователю напрямую и принимаемая `SET ROLE`;
  строка с `role_name` — роль, выданная роли и включаемая вместе с ней, на любую
  глубину; уже включённые роли из охвата исключены), и затем один вопрос к
  `system.grants` о grants достижимых ролей. Write access type среди них —
  `access.role_writable`; отказ или неполный ответ любого из двух вопросов —
  block, без утверждения о ненаблюдаемых правах. `readonly=1/2` переключением
  роли не снимается (24.8.14.39: ни `SET ROLE`, ни HTTP-параметр `role` не
  применяют настроек роли), а имя роли в литерале вопроса пишется с удвоенными
  обратной косой чертой и кавычкой: одиночная черта называет другую роль или
  никакую. ClickHouse-гейт-пользователь, read-only по grants, нуждается в `SELECT`
  на `system.role_grants` помимо `system.grants`, иначе `dwh.access` блокируется.
  Column reach неизвестен; пустой policy catalog остаётся `[]`, непустой — unknown.
  Security сообщает `security.not_observed`, не выдумывая unreadable/filtered.
  Unknown reach не доказывает физическое отсутствие скрытой ClickHouse-колонки
  или unenforced classification; известные типы и PostgreSQL absence проверяются.
  При `readonly=1/2` eligible runtime probe сохраняется с security REVIEW. На
  PostgreSQL — `has_table_privilege` плюс проверка на суперпользователя, плюс
  `has_any_column_privilege` для колоночных INSERT/UPDATE по всей витрине: табличный
  вопрос отвечает false роли с грантом `UPDATE (revenue)`, хотя она пишет
  (PostgreSQL 16.15, вживую). Superuser-флаг текущей роли читается из
  `pg_roles.rolsuper`: у current role без LOGIN нет строки в `pg_user`, поэтому
  этот view отвечает NULL (PostgreSQL 16.15, вживую). PostgreSQL-family
  ядро до 9.5 — 9.4 лежит в основе Greenplum 6 и Greengage 6 — не имеет row-level
  security: `pg_roles.rolbypassrls`, `pg_policy` и `pg_class.relrowsecurity` не
  существуют, identity-вопрос падает с undefined column (SQLSTATE `42703`;
  ядро PostgreSQL 9.4.26, вживую). Только после этой ошибки collector спрашивает
  `server_version_num`; при значении ниже `90500` повторяет identity без `BYPASSRLS`,
  грейдит роль по прежним правилам и не спрашивает row-policy каталог ни для одной
  витрины (`bypasses_row_security=null`, `row_policies=[]`, `row_security_enabled=null`).
  Версия записана в facts; clean detail `dwh.security`, сообщающий покрытие, называет
  ядро, а detail окружения без читаемых витрин сохраняет текст. Во всех остальных
  случаях undefined-column ошибка поднимается как прежде; ядро, ответившее на identity,
  получает прежние вопросы в прежнем порядке. Границы: собственные каталоги и EXPLAIN
  Greenplum/Greengage не проверены, PostgreSQL 9.5/9.6 по-прежнему падают на
  отсутствующем `pg_policy.polpermissive`, ядра старше 9.4 не покрыты из-за `to_regclass`,
  версия ответившего на identity ядра не записывается. Отказ или пустой ответ
  табличного или колоночного privilege-вопроса
  не подтверждает read-only: `dwh.access` — block с evidence о неотвеченных правах,
  exact runtime SQL не исполняется. Отсутствующее или NULL поле в непустом privilege-ответе
  также не подтверждает read-only; evidence называет конкретные неотвеченные права
  и витрину. Обе группы вопросов продолжают задаваться по всем витринам скоупа,
  доказанные grants сохраняют приоритет в evidence и table/column deduplication.
  Отказ или пустой ответ identity-вопроса также
  блокирует доступ: роль — `unknown`, superuser и `BYPASSRLS` не установлены,
  `bypasses_row_security=null`; write-privilege вопросы и exact runtime SQL не
  выполняются. Finding описывает неподтверждённый read-only, не приписывая неизвестной
  роли способность писать. Частичная строка, NULL в identity-поле или пустое имя также
  не подтверждают read-only: известное имя сохраняется, evidence называет неотвеченные
  поля, write-privilege вопросы и exact runtime SQL не выполняются. Обход RLS — true при
  доказанном superuser или `BYPASSRLS`, false только при двух известных отрицательных
  флагах, иначе null. Доказанный superuser сохраняет прежнее writable evidence и true
  bypass даже без остальных identity-полей. `RoleFacts.name` и `EnvironmentFinding.subject`
  сохраняют точные непустые identifiers, включая значимые пробелы quoted-имён; общий
  `NonBlankText` не меняется. Privilege-функции отвечают только за `current_user`,
  поэтому один вопрос находит роли, в которые session user может переключиться через
  `SET ROLE` (PostgreSQL 16 — опция `SET`, раньше и в Greenplum/Greengage — членство),
  включая самого session user за role default; superuser-роли остаются в вопросе
  и тогда, когда текущая роль их наследует, — членство не передаёт атрибут `SUPERUSER`.
  Их табличные и колоночные write-права спрашиваются по каждой витрине одним вопросом,
  а достижимый superuser, пишущая роль или неотвеченный вопрос — `access.role_writable`.
  Табличные вопросы также читают владельцев витрины (`pg_class.relowner`) и её схемы
  (`pg_namespace.nspowner`): `pg_has_role(..., 'USAGE')` учитывает наследуемые права,
  а для достижимых ролей принимает их oid. Владение даёт `read_only=false` независимо
  от DML grants; evidence называет витрину, владельца и текущую роль либо `SET ROLE`.
  NULL, пустое имя владельца или неотвеченное владение не устанавливает read-only.
  Все PostgreSQL-вопросы витрины сохраняют регистр схемы и таблицы: наличие сравнивает
  точные значения каталога, COUNT/MAX заключает обе части в двойные кавычки, а функции
  привилегий и `to_regclass` получают это же имя внутри строкового литерала, например
  `'"dm"."Sales"'` или `'"DM"."sales"'`. Это относится и к SET ROLE, типам и чтению колонок,
  политикам и обходу RLS владельцем. Literal без cast подходит аргументу `cstring`
  у `to_regclass` ядра 9.4; RLS-вопросы там по-прежнему не задаются. Оба движка делят имя
  по первой точке на две части: `a.b.c` означает схему/базу `a` и таблицу `b.c`.
  COUNT/MAX проверяет каждую часть целиком; точка внутри второй части или двойная кавычка
  дают `UnsafeIdentifierError` до чтения. Отсутствие и нечитаемость PostgreSQL сообщаются
  раньше; отказ COUNT/MAX следует [существующей границе без bundle](specs/environment-readings.md#scenario-a-present-mart-needs-an-unsupported-identifier).
  Контракт ответов —
  `tests/test_postgres_relation_identity.py`, байты обычных вопросов — `tests/test_catalog_literals.py`.
  Отдельный факт витрины
  `owner_bypasses_row_security` читает владение текущей роли вместе с
  `NOT relforcerowsecurity`: при true политики не дают выводов о фильтрации или пустом
  наборе. При наличии политик и `row_security_enabled`, отличном от false, возникает
  `security.row_security_bypassed`: detail называет освобождение роли от row security
  (superuser или `BYPASSRLS`), права владельца при выключенном FORCE или оба основания
  и сообщает, что политики не фильтруют
  прочитанное этой сессией, без утверждения о различии строк у потребителей.
  При false политики не применяются для любой сессии: нет filtered, denies-all или
  bypassed, и эти политики не считаются ограничением для sensitive-классификации.
  При null сохраняются прежние правила. Владение схемой и владение только после
  `SET ROLE` этот факт не включают. Для view факт означает только права её владельца
  при выключенном FORCE и относится к собственным политикам view, которых у неё нет.
  Владение, DML grants и RLS базовых таблиц view, секций и наследующих таблиц витрины
  не спрашиваются. На ядре 9.4 вопросы
  владения остаются, вопрос FORCE не задаётся, факт обхода — null. Контракт ответов
  закреплён в `tests/test_postgres_mart_ownership.py`. Живая проверка (PostgreSQL 16.15 и
  ядро 9.4.26, одноразовые кластеры, 2026-10-31; каждый опыт — в откатанной транзакции):
  владелец с отозванными DML-правами получил отказ на `INSERT`, выдал себе `INSERT` и
  записал; он, наследующий член его роли и члены `NOINHERIT` после `SET ROLE` добавляли
  колонку, удаляли витрину и выдавали `INSERT`; сессия за role default после `SET ROLE NONE`
  добавляла колонку в витрину и удаляла её; владелец схемы и его члены удаляли чужие витрину
  и view. На 16.15
  владелец и наследующий член читали обе строки при политике, пропускающей одну, и одну
  при FORCE; члены `NOINHERIT` без `SET ROLE`, владелец схемы и читатель — одну; роль
  `BYPASSRLS` — обе. При политике и никогда не включённом RLS читатель, владелец и
  `BYPASSRLS` читали обе строки; политика и включение RLS на view отклонены (`42809`). На
  21 сессии каждого ядра коллектор 788e184 везде отвечал `read_only=true`, этот — false для
  14 сессий, владеющих витриной или схемой либо достигающих владельца, и true для читателя
  и `BYPASSRLS`. На 16.15 владелец и наследующий член на `dm.mart` и роль `BYPASSRLS`
  получают `security.row_security_bypassed` с названием освобождения (у 788e184 владельцы
  получали `security.row_filtered`); владелец витрины без политик не получает
  `security.row_policy_denies_all`; на витрине без RLS row-security findings нет (у 788e184 —
  `row_filtered` читателя и владельца и `row_security_bypassed` роли `BYPASSRLS` с
  утверждением, что gate прочитал строки, которых не получают потребители). Остальные
  row-security findings у двух коллекторов совпадают, на ядре 9.4.26 их нет ни у одного.
  Стенды Greenplum и Greengage не запускались.
  Каждый catalog/statistics-вопрос штатной пробы, включая полный `COUNT`/`MAX`, получает
  серверный таймаут `environment_query_timeout_ms` (по умолчанию 30 000 мс, строго больше
  нуля): PostgreSQL заново задаёт `statement_timeout` перед вопросом, ClickHouse передаёт
  per-query `max_execution_time`, `limit=0`, `offset=0` и `throw` для всех одиннадцати
  overflow modes в режимах 0 и 2. Перед первым вопросом bounded catalog callable одним
  запросом читает 13 значений: readonly, max_execution_time и все overflow modes, без
  per-query settings; readonly не меняет. В режиме 1, как у capture (§8.4.1), требуется
  собственный положительный конечный max_execution_time не выше
  environment_query_timeout_ms / 1000 и throw у каждого overflow mode. Дополнительный
  вопрос к system.settings проверяет по одной строке limit и offset с value='0' и
  changed=0; запросы каталога затем идут без per-query settings. Отказ остаётся
  ClickHouseError, не признаком отсутствия прав.
  Без timeout_ms сохраняется прежний режим фабрики. Превышение называет настройку и
  значение; оно остаётся ошибкой исполнения, не фактом отсутствия доступа. Таймаут runtime
  не покрывает эти вопросы. Внедрённый `RunQuery` отвечает за собственные ограничения.
  Границы — `SECURITY DEFINER`-функции, BYPASSRLS достижимой роли,
  `CREATEROLE`/`ADMIN OPTION`/`ROLE ADMIN`. Пустая витрина —
  `freshness.unknown`, потому что `max(Date)` по нулю строк в ClickHouse равен `1970-01-01`,
  а не NULL. `dwh.security`: досягаемость роли, через которую собрано evidence, — колонка
  метрики, которую роль не может выбрать, **block** (метрику там не посчитать); row-политика,
  применяющаяся к сессии, **review** (числа реальные, но это числа подмножества); включённый
  row security без permissive-политики для этой роли — **block**, потому что витрина отдаёт
  пустой ответ и не отдаёт ошибки; сессия с освобождением роли от row security (superuser или
  `BYPASSRLS`) либо правами владельца витрины при выключенном FORCE — **review**, если политики
  сообщены и переключатель row security не false: эти политики не фильтруют прочитанное этой
  сессией; объявленная классификация
  confidential/restricted, которую движок для этой роли ничем не ограничивает, — **review**
  (§10.1: ограничение обязано жить в роли или в детерминированном rewrite, а не в документе);
  недоступный роли access-каталог — **review**, потому что «не вижу политику» не значит «её
  нет». Чистая сводка security считает явные подтверждения чтения запрошенных
  колонок и ответы о row policies отдельно, по вопросам (витрина, колонка времени).
  Учитываются только однозначно атрибутированные существующие читаемые витрины;
  пустой список политик — ответ, пустая карта прав — ноль подтверждённых колонок.
  Покрытие сравнивается со всем скоупом, вывод ограничен наблюдаемыми фактами;
  отсутствие колонки в PostgreSQL-каталоге по-прежнему оценивает `dwh.physical`.
  При нуле фактических наблюдений чистый код — `security.not_run`, и проверка
  появляется в `What was not done`. Хотя бы одно подтверждение запрошенной колонки
  или ответ о политиках сохраняет `security.unfiltered`, включая неполное покрытие.
  Findings сохраняют приоритет; status, verdict и detail прежние.
  Механизмы у движков **разные**, и это проверено на стендах, а не вычитано: ClickHouse
  прячет неразрешённые колонки из `system.columns` (поэтому досягаемость читается из
  `system.grants`, включая partial revoke, а `check_physical` не имеет права называть такую
  колонку отсутствующей) и применяет политику только к тем, кого она называет; PostgreSQL,
  наоборот, показывает все колонки в `pg_attribute`, отвечает `has_column_privilege` и при
  `relrowsecurity` требует хотя бы одну permissive-политику. Отдельно:
  `has_table_privilege(…, 'SELECT')` у роли с колоночными грантами равен **false**, хотя роль
  витрину читает, — поэтому читаемость спрашивается через `has_any_column_privilege`, иначе
  гейт блокировал бы релиз по витрине, которую сам только что прочитал. `dwh.cost` разделяет
  plan и runtime evidence exact reference-запроса шага 6. Чистая сводка считает
  проверенные потолки строк из планов и байтов/времени из exact-query runtime evidence
  относительно всех объявленных потолков. Учитываются только вопросы с однозначным
  чтением существующей доступной витрины, без deny-all и с compiled SQL; нулевой
  counter и подтверждённый enforced bound учитываются, отсутствие факта — нет.
  Неполное и нулевое покрытие названы явно; положительный вывод относится только
  к проверенным потолкам. Clean code — `cost.within_budget` только при хотя бы
  одном допустимом сравнении объявленного потолка; иначе `cost.not_run`, и проверка
  попадает в `What was not done`. Findings, status и verdict от этого не меняются.
  `max_scanned_rows` спрашивается
  **только планом**: `EXPLAIN ESTIMATE` и `EXPLAIN` без `ANALYZE`. План дороже объявленного
  потолка — **review** (число верное, выпускать ли — решение владельца), объявленный потолок
  без оценки — тоже **review** (проверка не прошла, а не прошла успешно). Оба движка умеют
  ответить молчанием, которое читается как ноль, и оба случая воспроизведены на стендах:
  ClickHouse отдаёт **пустую** оценку, когда план не читает ни одного парта — тривиальный
  `count()` из метаданных или витрина на `Memory`, чьи строки запрос всё-таки читает;
  PostgreSQL считает строки скан-узла **после** фильтра (`WHERE store_id = 1` — 600 → 30) и
  вообще не строит скан-узел для витрины, опустошённой row security (`One-Time Filter:
  "false"`). Читается скан-узел, а не корень плана: на стенде корневой Aggregate сказал
  `Plan Rows: 60` над `Seq Scan`, сказавшим 600. `max_scanned_bytes` и `timeout_ms` из планов
  не выводятся. Для них IO-слой запускает exact SELECT только после проверки dialect,
  read-only роли, читаемости витрины и того, что row security её не опустошил. ClickHouse
  добавляет `FORMAT Null`, чтобы не материализовать ответ, применяет `max_bytes_to_read` и
  `max_execution_time` с overflow=`throw`, а после успеха сохраняет доступные поля driver
  summary (`read_bytes`, `elapsed_ns`, `query_id`). Если public command API драйвера summary
  не вернул, завершение под точными engine limits всё равно доказывает ненулевые границы;
  нулевая граница без соответствующего counter остаётся неизмеренной. Точный локальный
  `ProgrammingError: Setting <name> is unknown or readonly` для переданной runtime-настройки
  оставляет все объявленные runtime-границы неизмеренными (`cost.not_measured`, **review**).
  Запрос без лимитов не повторяется. До вопросов сессии runtime отказывает тексту с SETTINGS
  времени или чтения байтов, включая leaf-варианты, а также со всеми overflow modes и
  profile; проверяет вложенные ветви и имена без учёта регистра (§8.4.1). Затем одним
  запросом читает 13 значений: readonly, max_execution_time и все одиннадцать overflow
  modes, без per-query settings. Режим 0 переводит в 2, режим 2 только подтверждает;
  режим 1 оставляет без исполнения
  и checked bounds, evidence называет причину и заканчивается
  `no declared runtime bound was measured`. Иной режим или неподтверждённое значение
  не разрешают запуск текста. Каждый исполняемый runtime-запрос получает per-query
  max_execution_time, limit=0, offset=0 и throw для всех одиннадцати overflow modes;
  при объявленном max_scanned_bytes также max_bytes_to_read=max(1, max_scanned_bytes).
  Превышение времени
  самого reviewed-запроса требует server code 159; превышение
  scanned bytes — code 307 и сообщения о превышении лимита чтения байтов, не строк или
  размера результата. Остальные driver errors сохраняют usage-error границу. PostgreSQL выполняет
  SELECT в read-only транзакции, проверяет `SHOW transaction_read_only = on` до текста,
  применяет transaction-local `statement_timeout` и
  отбрасывает строки через потоковый cursor; честного exact-query `scanned_bytes` PostgreSQL
  не отдаёт. Это проверено по native API PostgreSQL 14–18: `EXPLAIN (ANALYZE, BUFFERS)`
  показывает non-distinct buffer accesses, `pg_stat_get_xact_blocks_fetched` — block read
  requests текущей транзакции, а `pg_stat_io` — I/O/cache events; появившийся в PostgreSQL 18
  `pg_stat_get_backend_io` сужает те же I/O-счётчики до одного backend, но не превращает
  physical reads и cache hits в байты, логически просканированные одним statement. Ни один
  из этих API не ставит byte ceiling. Поэтому потолок остаётся `cost.not_measured`
  (**review**) без пересчёта planner cost, buffer blocks или I/O bytes в придуманные scanned
  bytes. Возобновление требует named trusted provider/extension с pinned контрактом
  query-scoped scanned bytes и enforcement. Независимый safety timeout 60 секунд не
  считается нарушением более длинного contract timeout. Превышение и отсутствие runtime
  evidence — **review**; успешное engine-enforced выполнение подтверждает границу. Метрика
  с потолком, но без скомпилированного reference-запроса даёт ровно один advisory
  `cost.plan_unavailable`,
  потому что шаг 6 уже назвал этот гэп, и находка на каждый потолок дала бы одной границе
  несколько весов. Typed `executions` сохраняются в evidence рядом с `plans`. Прогон без
  `--dwh` выносит все пять проверок как `check.not_configured` — ответ, а не пропуск: чистый
  bundle не должен читаться как полная верификация.
- «Reject blocking semantic gaps» останавливает последовательность ТОЛЬКО на двух гэпах.
  `gap.contract_invalid`: непрочитанный контракт отсутствует в графе, и diff назвал
  бы это удалённой метрикой. `gap.metric_duplicate`: у metric id два контракта, diff
  сравнил бы последний узел id, а поиск метрики по id читает первый; какой первый и какой
  последний, решают версия, затем digest байтов (verifier 117). Старый
  контракт запинненной метрики рядом с текущим в base блокировал выпуск из `metrics/` и
  давал `pass_with_advisory` из `metrics/archive/` (verifier 110;
  [two contracts of one metric id](specs/repeated-metric-contracts.md)). Причина в
  `check.not_run` называет гэп, при обоих — оба через `; `. Pin продукта, которого
  candidate не держит, становится `not_compared` только при `gap.contract_invalid`: дубль
  другой метрики не говорит, загрузился ли контракт этой. С настроенным DWH шаг 7 по-прежнему
  спрашивает о запинненной метрике по id, а из двух её контрактов в candidate — о том, который
  находит поиск по id (наименьшая версия, затем наименьший digest байтов; до verifier 117 —
  чей файл прочитан первым): спросит ли `dwh.cost` план бюджета, который объявляет только один
  из них, и что он ответит, следует этому порядку. Выпуск заблокирован в любом случае: pin
  `ambiguous`, и `semantic.gaps` блокирует. Остальные blocking-гэпы
  (dangling join, отсутствующее
  поле метрики, таблица без имени, объявления одного id, которые расходятся) описывают
  правдивый граф с названной дырой — diff и
  impact по нему по-прежнему стоит читать, а сам гэп уже блокирует релиз. Пропущенные шаги
  выходят как `check.not_run` (review), не как pass. Таблица, которую модель объявляет с
  пустым именем, в граф не входит ни узлом, ни полями: её id — её имя, и изменение таблицы
  с пустым id diff назвать не может. Она — `gap.table_unnamed` (block) по адресу
  `tables.<индекс>.name`. Граф держит один узел на id таблицы, поля и join'а: diff читает
  граф по id и берёт последний узел, гейт и v1-модель — первый, и о графе с двумя узлами
  одного id они ответили бы врозь. Метрики — исключение: узел на каждый контракт остаётся,
  а id становится `gap.metric_duplicate` (§7.4). То, что модель объявляет больше одного
  раза, — один узел
  и advisory `gap.table_repeated`, `gap.field_repeated`, `gap.join_repeated`, когда
  объявления дают графу одно и то же, и `gap.table_conflict`, `gap.field_conflict`,
  `gap.join_conflict` (block) без узла, когда не дают: какое из них модель имеет в виду,
  сказать нельзя
  ([what a model declares that the graph cannot hold](specs/model-declarations-snapshot.md)).
- Шаг 5 инвалидирует asset по трём разным причинам, но одной проверкой
  (`assets.invalidated`): семантическое изменение сдвинуло число под ним
  (`asset.stale_snapshot` и коды из diff'а), metric pin asset'а не резолвится в candidate
  snapshot ровно в один контракт на запинненной версии
  (`asset.metric_ref_version_mismatch`, `asset.metric_ref_ambiguous`,
  `asset.metric_ref_absent`, block; `ambiguous` гейт на native snapshot не выносит —
  такой candidate несёт `gap.metric_duplicate`, и шаг 5 не запускается), или его
  reviewed `reference_query` читает
  витрину или колонку, которой этот snapshot не управляет (`asset.query_ungoverned`,
  `asset.query_ungoverned_field`, §7.5). Вопрос один — перестал ли asset быть
  доказательством, — поэтому и проверка одна, но summary code
  называет решившую причину, а detail — сам повод (та же конвенция, что у
  `results.provenance` и environment-проверок): счёт «1 из 1» одинаков для сдвинувшейся
  формулы и для запроса по чужой витрине, а чинить их надо по-разному, и в owner-отчёт
  (§15.2) попадает именно detail. Pin findings стоят между findings семантического
  изменения и reviewed-запроса и независимы от обоих: stale asset сохраняет
  `asset.stale_snapshot` и всё равно получает grading pins; удалённая метрика даёт
  `asset.metric_removed` и `asset.metric_ref_absent`. Base не сравнивается: исторический
  snapshot может держать старую версию, несколько контрактов или ни одного. Payload
  несёт `metric_pins` с ref asset'а, pin как записан, candidate versions по возрастанию
  с повторами и outcome. Без findings detail продолжен счётом
  `; <t> of <t> metric pin(s) match the candidate snapshot`, если pins есть.
- Шаг 8 берёт кандидатные результаты из порта `ResultSource`. Отсутствие ответа —
  `insufficient` (review), никогда pass: сравнение, которого не было, не
  доказывает, что число не поехало. Продукт, у которого вообще нет verified asset
  с ожидаемым результатом, получает `result.no_expectations` (advisory). Раз число
  **приходит**, а не считается здесь, шаг несёт вторую проверку — `results.provenance`
  (§8.4): `results.reconcile` отвечает, сходятся ли два числа, а provenance — про то ли
  это число вообще. Разные вопросы, поэтому и разные проверки: снятое месяц назад на
  другом кластере число сходится идеально.
- Проверка `evidence.bundle` есть в отчёте, но не в bundle: она оценивает
  повторную верификацию самого bundle, а проверка не может адресовать артефакт,
  который валидирует.
- `CheckResult` намеренно без `started_at`/`duration_ms`: стенные часы внутри
  content-addressed артефакта ломают воспроизводимость (§9.1), а наблюдаемость
  живёт в trace (§13), не в evidence.

### 8.3 Semantic diff

| Изменение | Default classification |
|---|---|
| Description/label only | advisory |
| Добавлена необязательная dimension | pass/advisory |
| Formula, numerator/denominator, grain или additivity | review/block по impact |
| Где определена формула: пин, замыкание во внешнем артефакте, начало или конец привязки | review |
| Timezone/calendar/null policy | block для affected verified assets |
| Freshness/data-quality preconditions метрики | ослаблены (длиннее окно, неупорядочиваемое окно, снят precondition) — review; ужесточены или то же окно записано иначе — advisory |
| Join path метрики | удалён — block; изменена cardinality — review; добавлен — advisory |
| Удалён field/metric/join path | block |
| Policy/classification ослаблена | block + security finding |
| Physical key/partition изменены | re-run physical gate |
| External field не отобразился в canonical graph | explicit gap, не silent pass |

Изменения названы `metric.freshness_relaxed`, `metric.freshness_tightened` и
`metric.freshness_restated`; одна правка может назвать несколько направлений.
`dwh.freshness` по-прежнему грейдит витрины против `freshness_max_age` продукта.
Изменения join paths метрики названы `metric.join_path_removed` / `metric.join_path_changed` /
`metric.join_path_added`; модельные `joins` сохраняют собственные правила `join.*`.
Сдвиг binding метрики, чью формулу определяет dbt `semantic_manifest.json`, назван
`metric.binding_changed` — и тогда, когда типизированная формула читается так же: правка
описания в dbt или конструкции, оставившей формулу `external_ref`, сдвигает замыкание
([ADR 0008](adr/0008-dbt-semantic-manifest-external-formulas.md), п. 9).

Impact graph строится по stable refs:

```text
source field -> metric -> verified asset -> chart -> decision product -> owner
```

**Chart-разрешение — evidence, а не грейдинг.** `resolve_impact` доводит цепочку до плитки:
чарт получает `computes_metric`, если его measure воспроизводит термы формулы (numerator на
самой мере, denominator — на её `denominator`; `transform`/`compare` остаются тем же базовым
агрегатом, поэтому плитка по-прежнему считает метрику), и `reads_field`, если запрос просто
называет изменённую колонку. Разные утверждения не смешиваются: в `ChartSpec` нет ссылки на
метрику, поэтому `computes_metric` — вывод, и делается он только по точному совпадению термов
IR-меры, не из произвольного operator SQL; `reads_field` читается из IR или из operator SQL
там, где statement сам атрибутирует колонку (идентификаторы ClickHouse — как написаны).
Термы берутся из **обоих** снапшотов: плитка, считавшая вчерашнее определение, — ровно та,
которую владелец должен открыть, когда определение поехало.

Разрешение идёт по дашбордам продуктов из `products_in_scope`, а не только по изменениям с
непустым `products`. Плитка, читающая колонку, которую не покрывает ни один metric contract,
— незадекларированная зависимость, и по правилу «записывается весь дифф» отчёт обязан
сказать, что видел её. Вердикт при этом не двигается: чарт не поднимает severity и не вводит
продукт в scope, а секция «Whose numbers this reaches» по-прежнему строится по `_reaching`.

Чего резолвер не отвечает — выходит именованным гэпом в `chart_gaps`, а не пустым списком:
`chart.opaque_sql` (операторский `raw_sql` не разобрать), `chart.sql_partial` (statement
выбирает `*`, читающую колонки: один `COUNT(*)` считает строки и колонок не читает,
а `COUNT(DISTINCT *)` зависит от всех колонок источника и остаётся звездой; и не `*` в части
statement, которую никто не исполняет: именованная CTE, которую не открыла
исполняемая ссылка, или scalar `WITH`, чей алиас не прочитала исполняемая колонка, — не
атрибутирует имя, несёт имя таблицы, которое не совпадает с таблицей плитки: голое, или
длиннее двух частей и не catalog-префикс этой таблицы, или читает колонку из table
function / subquery, которую statement не именует), `chart.metric_unread`
(разобранный operator SQL не говорит, считает ли плитка изменённую метрику: агрегат из
произвольного SQL этот срез не читает; отдельный код, потому что это другое утверждение,
чем частичное чтение колонок), `chart.dashboard_spec_missing` (spec не загружен прогоном),
`chart.formula_untyped` (`external_ref`/`reviewed_sql` не несут термов — тот же гэп, что и
у reference SQL шага 6), `chart.metric_unknown` (определение метрики не передано резолверу).
Три metric-derived кода записываются только пока резолвер обходит изменение, которое
достигает продукта в scope: гэп отвечает на вопрос, который задал продукт в scope, а
изменение, от которого никто в scope не зависит, такого вопроса не задаёт — его гэп был бы
шумом в том месте отчёта, куда владельца просят смотреть. `chart.metric_unread` спрашивается
при этом по дашборду: гэп на плитке raw-SQL возникает, только когда продукт в scope,
доставляющий именно этот точный pinned ref, декларирует одну из изменённых метрик —
объединением метрик всех доставляющих продуктов (общий дашборд спрашивает объединение;
смешанное изменение фильтруется по каждому дашборду независимо; две версии одного дашборда —
два ref и не сливаются; порядок продуктов не влияет). Дашборд, который доставляет только
продукт, не декларирующий ни одной изменённой метрики, не теряет ответ «не эта плитка» —
этого вопроса у него никто не задавал. `chart.metric_unknown` и `chart.formula_untyped`
остаются уровнем изменения: их subject — метрика, не плитка. Термы при этом разрешаются для
каждого изменения, поэтому `computes_metric` на недостигающем изменении остаётся evidence
незадекларированной зависимости, а не гэпом. `chart.opaque_sql`, `chart.sql_partial` и
`chart.dashboard_spec_missing` остаются свойствами входов.
Правило скрытого чтения — контракт резолвера, а не перечень конструкций: выражение, которое
он не разворачивает в чтения колонок, оставляет плитку прочитанной частично, а не ответом
«не эта плитка». Пустой ClickHouse `map()` — обычное значение, не шаблон; настоящий
`{{ … }}` оставляет гэп и при наличии `map()` в том же SQL. Сегодня гейт узнаёт
именованный набор случаев этого контракта — `{{ … }}`,
`COLUMNS('re')`, ключ `JOIN … USING`, словарное семейство ClickHouse и семейство
`joinGet` / `joinGetOrNull`; конструкция вне набора — дыра детектора, не гарантия, что
плитка прочитана целиком. Для chart impact `COLUMNS('re')` учитывается только в
исполняемой части statement: селектор в непрочитанной CTE или scalar `WITH` не даёт
`chart.sql_partial`, а открытая ссылка сохраняет гэп. Ключ `JOIN … USING` в chart impact
следует тем же гейтам: непрочитанный JOIN не оставляет гэпа, достижимый оставляет.
Governance reviewed asset SQL на ClickHouse также уточняет достижимость `COLUMNS`
и точный набор ключей `JOIN … USING` через общий обход; общий extractor и
PostgreSQL governance сохраняют whole-AST область.
`WHERE region IN rev` /
`WHERE region IN dm.rev` читается как `IN (SELECT * FROM <name>)`: плитка выбирает `*`
из этой таблицы, поэтому изменение колонки той таблицы — `chart.sql_partial` (звезда),
а не молчание «не эта плитка», в точности как у подзапросной формы. Алиас на том же
месте — не колонка:
`WHERE region IN allowed` при `WITH […] AS allowed` не приписывает `allowed` таблице
плитки и не открывает именованную CTE. Голое имя на правой стороне `IN`, которое не
видимый алиас, открывает именованную CTE того имени, как неквалифицированный `FROM`;
видимый scalar WITH- или SELECT-алиас с тем же именем выигрывает у CTE, и табличная
форма тогда молчит там, где подзапросная открыла бы CTE (F-T-14-3).
ClickHouse `SETTINGS` не добавляет чтения имени или значения настройки и не открывает alias.
Единственное именованное исключение — `additional_table_filters`: его SQL row filter не
разбирается, поэтому добавляет `chart.sql_partial`; `additional_result_filter` — фильтр
результата и чтения колонки таблицы не добавляет.
Словарный вызов — чтение governed-объекта: `dictGet('dm.rev', 'revenue', region)` читает
атрибут `revenue` словаря `dm.rev`, а `extract_column_refs` видит только ключ `region`.
Промолчать о нём значило бы объявить плитку прочитанной целиком и снять её ответом «не эта
плитка» для изменения `dm.rev.revenue`. Поэтому семейство `dict…` — default-deny. Геттер из
закрытого набора (`dictGet`, `dictGetOrDefault`, `dictGetOrNull`, `dictGetAll` и
`dictGet<Type>` / `…OrDefault` / `…OrNull` для целых 8…256, float32/64, decimal32…256, date,
date32, datetime, datetime64, uuid, ipv4, ipv6, string, bool) с литеральными словарём и
атрибутом — или кортежем атрибутов — разворачивается в чтения `<словарь>.<атрибут>` и сводится
как чтение таблицы, в том числе для правила метрики. Любой другой вызов — нелитеральный
аргумент, `dictHas` / `dictIsIn`, иерархия, функция, которую код не знает, — оставляет плитку
прочитанной частично (`chart.sql_partial`) с клаузой «whose dictionary read this run could
not name»: membership-тест тоже читает словарь, только не называет что, а функция, добавленная
в ClickHouse позже, должна стать дырой, а не молчанием. Считаются только вызовы, которые
statement исполняет: вызов в CTE, которую не называет ни FROM/JOIN, ни голое `IN <name>`,
или в scalar `WITH`, чей
алиас не читает исполняемая часть statement, — не чтение и не непрочитанная часть. Обе
формы scalar `WITH` идут за своим алиасом, когда его читает исполняемая часть — голое имя
или обращение к элементу кортежа (`t.1`, `t.name`); именованная CTE, включая
`WITH x AS ((SELECT …))`, достижима только через FROM/JOIN или голое `IN <name>`, которое
не видимый алиас. Запрос, вложенный
в тело scalar `WITH`, — часть этого `WITH`: он исполняется, когда `WITH` жив, и именованные
CTE, которые он называет, и `WITH`, которые он объявляет, идут по тем же правилам. Правило
звезды то же. Алиас, прочитанный только внутри CTE, которую statement не исполняет, scalar
`WITH` живым не делает. Ссылка внутри вложенного scalar `WITH` или named CTE связывается с
ближайшим объявлением, когда такое связывание однозначно: внутреннее `WITH 1 AS a` не
открывает скрытое внешнее `a`, в том числе для dictionary, Join-table и star reachability;
внутренняя named CTE также не открывает внешнюю с тем же именем для `FROM` или `IN <name>`.
ClickHouse сопоставляет эти имена с точным регистром: вложенное `a` не затеняет
внешнее `A`, в том числе для `FROM` и `IN <name>`. Различный регистр не объединяет
соседние объявления; кавычки сохраняют написание имени. Общее правило применяется
к звёздам, `COLUMNS`, `JOIN … USING`, dictionary- и Join-table-вызовам.
Self-reference и дубликаты одноимённых объявлений на одном уровне остаются conservative и
могут пере-сообщать. Обычная двухчастная колонка `t.region` при единственном явном алиасе
именованного табличного источника `FROM`/`JOIN … AS t` своего SELECT читает таблицу, а не scalar `WITH t`.
Tuple-доступ `t.1` и отдельная ссылка на scalar alias по-прежнему открывают его. Database
qualifier `dm.sales_daily.revenue` не открывает `WITH … AS dm`, когда точно называет
единственный неалиасированный именованный источник своего SELECT и имя `dm` не занято
другим источником. При несовпадении, дубликатах, конфликтующем алиасе или источнике с
catalog связывание остаётся conservative. Известные гэпы правила названы, а не скрыты.
Семейство Join-таблицы — тот же контракт, что и словарное: `joinGet('dm.rev', 'revenue', key)`
читает колонку `dm.rev.revenue`, а `extract_column_refs` видит только ключ. Закрытый набор
читателей — `joinGet` и `joinGetOrNull` (без учёта регистра); литеральные таблица и одна
колонка разворачиваются в чтение `<таблица>.<колонка>` и сводятся как чтение таблицы, в том
числе для правила метрики. Кортеж колонок — не сигнатура ClickHouse, поэтому не чтение, а
клауза. Любой другой `joinget…` — нелитеральный аргумент, идентификатор вместо литерала,
неизвестное имя — `chart.sql_partial` с клаузой «whose Join table read this run could not
name». Достижимость та же, что у словаря: считаются только вызовы, которые statement
исполняет.
Разобранный operator SQL, который атрибутирует каждое чтение и не пересекается с изменённым
полем, — ответ «не эта плитка», а не дыра; то же для метрики, чьих колонок-термов statement,
прочитанный целиком, не называет. Голое `FROM sales_daily` при `query.table = dm.sales_daily`
квалифицируется схемой плитки, чтобы id совпал с IR-путём; `FROM cat.dm.sales_daily` —
та же таблица с catalog-префиксом, любое другое многочастное имя — `chart.sql_partial`.
Метрика, типизированная на одной стороне и внешняя на другой, даёт и плитку, и гэп: обе
половины правдивы. Detail проверки `impact.products` раскладывает плитки по коду гэпа,
чтобы четыре числа делили плитки, которых коснулись изменения продукта: названные; из
неназванных — чей SQL не разобрали, прочитанные частично, прочитанные целиком, но не
сведённые с изменённой метрикой. Полностью прочитанная плитка больше не попадает в
«не разрешена».

**Записывается весь дифф, грейдится только дошедшее.** `resolve_impact` оставляет в
payload каждое изменение, включая те, чей список продуктов пуст: отчёт обязан говорить,
что видел. Но прогон проверяет ОДИН продукт, поэтому вердикт и секция «Whose numbers this
reaches» строятся только по изменениям с непустым `products` (`release_gate._reaching`) —
иначе change чужой метрики поднимал бы вердикт продукта, которого он не касается. Сам
change при этом не исчезает: его по-прежнему называет `semantic.diff` — это находка
снапшота, а не продукта.

По той же причине verified assets сужаются до тех, что называют метрики проверяемого
продукта (`use_cases._load_assets`): чужой asset иначе инвалидировался бы на этот вердикт,
а его сверка запечатывала бы в bundle claim о числе, которого продукт не отдаёт. Версии
игнорируются с обеих сторон — резолвится ли пин, спрашивает `decision validate`.

### 8.4 Result reconciliation

- Schema сравнивается до values: names, logical types, nullability и units.
- После schema step каждая колонка читается по имени отдельно в каждом result:
  values, business key, контрактный порядок строк и строка, названная aggregate check.
  Перестановка колонок сама по себе не является difference; native capture по-прежнему
  требует порядок колонок asset.
- Rows канонизируются по объявленному business key; если key не уникален,
  проверка завершается `needs_review` или `block`, а не случайной сортировкой.
- Integer/decimal сравниваются точно; float допускается только с metric-specific
  absolute/relative tolerance.
  При загрузке контракта `float_absolute` и `float_relative` должны быть неотрицательными:
  отрицательное значение — ошибка валидации с именем поля и значением, до сравнения.
  `0` и положительные значения разрешены; `NaN`, бесконечности и `-0` уже отвергаются
  типом `DecimalString`.
  Float сравнивается как binary64-значение: точная разность против точного объявленного
  допуска, без приближения разности, отношения или допуска в binary64.
  Нечисловое значение сравнивается по виду: бесконечность равна бесконечности того же
  знака (включая float за пределом binary64), NaN кандидата против числа — `value.changed`,
  ожидаемый NaN не решает свою ячейку (`value.expected_nan`, `insufficient`, если больше
  ничего не доказано), а найденная по business key строка уже решает ячейки ключа.
  По живым фактам ClickHouse 24.8.14.39 даёт `nan` на `0/0` во Float64, PostgreSQL 16.15
  считает `'NaN' = 'NaN'` истиной — гейт не следует ни той, ни другой SQL-семантике.
- Integer/decimal значение business key и `group_by` агрегатной проверки отождествляется
  по числу: `0.4120` и `0.412` — один ключ, две такие строки — неуникальный ключ.
  Non-finite или нечисловое значение и ключ другого типа — по записанной строке;
  NULL сохраняется. Детали называют ключ так, как его записал свой result;
  группу — по первой строке группы, контрактный порядок — по записанным ключам каждого result.
- `NULL`, missing row, zero и empty set — разные состояния.
- Order учитывается только когда он является частью контракта (rank/top-N).
- Bounded/truncated result не может доказывать полную числовую эквивалентность.
- Aggregates получают metamorphic checks: partition conservation, share sum,
  ratio reconstruction и additive decomposition.

Граница supplied results: `ResultSet` проверяет форму таблицы, но не соответствие каждой
ячейки типу и `nullable` колонки. В integer-колонке `nullable: false` вне объявленного
business key принимается `NULL`; при сравнении такого результата с собой исход —
`equivalent`. Так же принимается строка `not-an-integer` в этой integer-колонке и при
сравнении с собой даёт `equivalent`.
Поэтому `result.equivalent` не подтверждает соответствие значений объявленным ограничениям
колонок. Native capture отдельно отвергает `NULL` в non-nullable колонке. Строгая проверка
значений supplied results требует отдельного изменения контракта и в T-129 не вводится.

Metamorphic checks объявляются явно в `tolerance.aggregate_checks`; comparator не выводит
роль колонки из её имени. Доступны четыре tagged-контракта:

- `partition_conservation`: внутри каждого `group_by` сумма `value_column` равна единственному
  повторённому `total_column`;
- `share_sum`: внутри каждого `group_by` сумма `share_column` равна `expected_sum` (по
  умолчанию `1`);
- `ratio_reconstruction`: в каждой строке `ratio_column = numerator_column /
  denominator_column * factor`;
- `additive_decomposition`: в каждой строке `total_column` равна сумме двух или более
  `component_columns`.

У каждого контракта своя decimal-string `absolute_tolerance` (по умолчанию `0`). Неизвестная
или нечисловая колонка, `NULL`, non-finite value и нулевой denominator дают `insufficient`.
Если инвариант нарушен в reference result, reference нельзя считать доказательством и исход
тоже `insufficient`; нарушение только в candidate означает `different`.

### 8.4.1 Provenance кандидатного числа

Сравнение говорит, сходятся ли два числа, и говорит это про то число, которое ему подали.
Дыры, которой оно не видит, ровно одна: число, снятое месяц назад, на другом кластере,
запросом, который никто не ревьюил, сходится не хуже правильного. Гейт запрос asset'а не
исполняет, поэтому происхождение числа приходит **декларацией** — `ResultAttestation`
(`origin`, `captured_at`, `environment_ref`, `semantic_digest`, `query_digest`,
`executed_by`), и задача проверки `results.provenance` — сделать эту декларацию проверяемой,
а не принятой на веру.

Штатная IO-команда `auto_bi decision capture` создаёт эту декларацию вместе с числом. Она
выбирает один positive asset, повторно пропускает его reviewed SQL через SELECT-only guard,
исполняет точный текст в сессии с проверенным режимом read-only, сверяет имена, порядок, типы и nullable-границу
ответа с ожидаемым `ResultSet`, затем пишет новый (без overwrite) recorded-results YAML.
Значения канонизируются до строкового контракта `ResultSet`; attestation получает digest
кандидатного semantic snapshot'а, среды и reviewed-запроса. Сам release gate остаётся pure и
читает этот файл как обычный вход.

PostgreSQL capture начинает явную транзакцию, задаёт `SET TRANSACTION READ ONLY` и
`SET LOCAL statement_timeout`, затем требует точный ответ `on` от
`SHOW transaction_read_only` на том же соединении. ClickHouse сначала одним вопросом без
per-query settings читает readonly, max_execution_time и все одиннадцать overflow modes. Режим 0
переводит в 2; режим 2 только подтверждает через getSetting тем же клиентом. Их запросы
получают max_execution_time, все overflow modes=throw, limit=0 и offset=0. В режиме 1 SET и per-query settings не отправляются:
capture требует собственный положительный конечный max_execution_time не выше
capture_timeout_ms / 1000 и throw у каждого overflow mode. Дополнительный вопрос читает
name, value, changed для limit/offset из system.settings: нужны обе строки, value='0' и
changed=0. getSetting и value показывают ноль даже при пользовательском limit/offset,
поэтому changed=1 вызывает отказ с именем настройки: readonly=1 не может её снять.
Нет строки, повтор или иная форма ответа — отказ. Режимы 0/2 этого вопроса не задают.
Отказ называет настроенный предел и значения сессии;
таймаут принятого режима 1 называет оба предела. Иной или неподтверждённый режим —
`ResultCaptureError`, reviewed-текст не отправляется. Проверки строковых параметров
PostgreSQL из T-126 сохраняются. Capture посылает обычный SQL на своём курсоре:
SAVEPOINT capture_query, текст, чтение строк и description, check_session,
ROLLBACK TO SAVEPOINT capture_query. Причина: psycopg увеличивает счётчик вложенных
транзакций до отправки SAVEPOINT и сохраняет это увеличение при ошибке команды.
Обе команды savepoint находятся вне query_errors(); ошибка любой из них даёт
`PostgreSQL session preparation failed: <class>: <reason>`, внешний ROLLBACK остаётся.
При ошибке текста, отказе проверки сессии или превышении предела capture откат к savepoint
не отправляется; исходный ответ сохраняется, в том числе connection-error при закрытии
соединения проверкой сессии.
Вопрос метаданных идёт после отката и проверки сессии, без нового SET; search_path и
statement_timeout снова имеют значения до текста. Внешняя транзакция capture и
транзакция runtime тоже используют force_rollback=True и заканчиваются ROLLBACK;
изменения set_config(..., false) не переходят к следующему вопросу.
После savepoint capture требует статус INTRANS, после внешнего отката capture/runtime —
IDLE. Иной статус закрывает соединение и даёт OperationalError подготовки; это проверяет
состояние и после подавленной psycopg ошибки rollback.

До вопросов сессии capture отказывает reviewed SETTINGS с max_execution_time,
timeout_overflow_mode, их leaf-вариантами, всеми overflow modes и profile: имена сравниваются без учёта регистра во всех
ветвях, включая подзапросы, через разбор guard. Сам guard такие SETTINGS по-прежнему
принимает. Runtime также запрещает max_bytes_to_read, read_overflow_mode и их leaf-варианты;
отказ называет настройку, checked bounds пусты. Метаданные пустого ответа обоих движков
читаются через `SELECT * FROM (\n{statement}\n) AS capture_metadata LIMIT 0`: завершающий
строчный комментарий не поглощает скобку. Для ClickHouse действует то же правило сессии.
SETTINGS limit/offset остаются разрешены как часть смысла текста, подобно LIMIT/OFFSET;
profile запрещён, поскольку может заменить защищённые настройки.

`Settings` задаёт положительные `capture_timeout_ms=30000`, `capture_max_rows=10000` и
`capture_max_bytes=16777216`. PostgreSQL читает через `cursor.stream(size=1)`, ClickHouse —
`query_rows_stream`; проверка размера идёт перед сохранением каждой строки. Байты — сумма
UTF-8 представлений `str(value)` ненулевых значений, не размер YAML или всей памяти процесса.
Первая строка сверх предела вызывает `ResultCaptureError` с именем и значением лимита;
частичный результат не возвращается, файл не создаётся. Предел времени применяется к
каждому SQL, включая запрос метаданных пустого ответа. Это не общий предел времени команды
и не предел памяти одного значения или блока драйвера. Поведение драйверов закреплено
подстановками в `tests/test_probe_safety.py`, `tests/test_clickhouse_session_limits.py`,
`tests/test_probe_completion.py` и `tests/test_postgres_savepoint.py`.
ClickHouse проверяет max_execution_time при обработке блоков, а не как жёсткий срок: в
записанных прогонах предел 50 мс срабатывал через 0,10–0,78 с по счёту сервера, а клиент
получал ответ вплоть до 3446 мс. В живом прогоне ниже COUNT/MAX с sleepEachRow над numbers(20),
max_block_size=1 назвал environment_query_timeout_ms=50 через 157 мс (HEAD завершил его за
2108 мс), capture без агрегата назвал capture_timeout_ms=50 через 128 мс (HEAD вернул 20
строк за 2103 мс). PostgreSQL распознаёт timeout по QueryCanceled и
английскому тексту `statement timeout`; иной текст остаётся ошибкой драйвера.
ClickHouse использует code драйвера, иначе Code: N. в начале сообщения, после перевода
строки или server response: ; только 159 означает таймаут. Имя таблицы TIMEOUT_EXCEEDED
не меняет другой код. Подготовка сессии и savepoint не входят в обработчик исхода SQL:
capture называет session preparation failed и причину драйвера, catalog/runtime сохраняют
ошибку драйвера без bounds или safety-timeout. Отказ check_session сохраняет connection failed.
Catalog с timeout_ms применяет те же условия readonly=1; таймаут называет собственный
max_execution_time и configured environment_query_timeout_ms. Без timeout_ms путь прежний.
Настройки смысла вопроса, например additional_table_filters и additional_result_filter,
принадлежат настроенной роли и здесь не проверяются. Нарушение profile constraints даёт
452 либо клиентский отказ драйвера.
Живой прогон T-128 на временных PostgreSQL 16.15, PostgreSQL 9.4.26 (ядро Greenplum 6 и
Greengage 6) и ClickHouse 24.8.14.39 записал ответы, перечисленные в известных границах
[контракта](specs/probe-execution-safety.md): отказы read-only транзакции, пределы времени и
размера, колонки пустого ответа, search_path, режимы сессий ClickHouse и коды ошибок. 8000
capture на обоих ядрах под statement timeout 1 мс или случайными внешними отменами не дали
ошибки вложенности транзакций psycopg. Greenplum и Greengage не запускались.

Ошибка драйвера при соединении, запросе или чтении ответа — `ResultCaptureError` адаптера:
`ClickHouseError` и `StreamFailureError` у ClickHouse, `psycopg.Error` у PostgreSQL-семейства.
Граница включает metadata fallback и потоковое чтение строк: обрыв после первого блока
не публикует частичный результат и не повторяет запрос. CLI отвечает exit 2, без stdout и
файла результата, одной строкой `cannot capture <asset id>: <ClickHouse|PostgreSQL>
<connection|query|session preparation> failed: <класс>: <текст>`. Пробельные последовательности текста сжимаются
до одного пробела; пустое сообщение представлено классом. Произвольные исключения в новый
перехват не входят ([контракт](specs/unanswered-engine.md)).

Три из четырёх её утверждений сверяются с тем, что гейт держит независимо:

| Что сверяется | С чем | Код при расхождении |
|---|---|---|
| snapshot снятия | canonical digest кандидата этого прогона | `provenance.other_snapshot` |
| среда снятия | `environment_ref`, о котором выносится вердикт | `provenance.other_environment` |
| исполненный запрос | digest reviewed `reference_query` asset'а (§7.5) | `provenance.other_query` |

Третья строка держится на том, что сам reviewed-запрос привязан к governed-модели:
`asset.query_ungoverned` и `asset.query_ungoverned_field` (§7.5, шаг 5) ловят случай, когда
`provenance.other_query` молчит именно потому, что число снято тем самым запросом — а
запрос читает чужую витрину или необъявленную колонку своей.

Четвёртое — **что runner действительно выполнил этот запрос** — здесь непроверяемо и не
заявляется. §9.3 теперь аутентифицирует producer и неизменность итогового evidence bundle,
но не превращает входную attestation в показание trusted runner: для этого private key
должен быть изолирован внутри capture/execution boundary. Что проверка убирает уже сейчас —
молчаливый случай: число без attestation называется `provenance.unattested`, а не проходит
через сверку, читающуюся как доказательство.

Остальные коды: `provenance.snapshot_unstated` / `environment_unstated` / `query_unstated`
(не назван тот, с чем есть что сверить), `provenance.hand_entered` и
`provenance.surface_export` (число введено руками или снято с BI-поверхности — это не
доказательство того, что витрина его считает), `provenance.stale_capture` и
`provenance.capture_after_run` (снятие старше объявленного продуктом `freshness_max_age`
или из будущего относительно прогона), `provenance.query_unreviewed` (у asset'а нет
reviewed-запроса — **advisory**: гэп в asset'е, и закрывать его владельцу).

Две границы держатся сознательно:

- **Ни одна находка provenance не блокирует.** «Не можем показать, откуда число» — вопрос
  владельцу; блокирует расхождение чисел, и это уже делает `results.reconcile`. Оценить
  один факт дважды значило бы дать ему двойной вес в вердикте.
- **Оценивается только поданное число.** Asset без кандидатного ответа уже `insufficient` в
  сверке; спрашивать, откуда взялось несуществующее число, — то же удвоение.

Equivalent-сверка по-прежнему выпускает claim, и claim несёт находки provenance
**caveat'ами** и ссылкой на её артефакт. Грейдинг остаётся у `results.provenance`, но
`result.equivalent`, прочитанный вне bundle, не должен уметь скрыть, что происхождение
числа установить не удалось (инвариант 5).

### 8.5 Чистый BI compile seam

Существующий `BIAdapter` смешивает compile и remote mutation. Для release gate
добавляется отдельный port:

```python
class BIContractCompiler(Protocol):
    target: TargetBI

    def capabilities(self) -> TargetCapabilities: ...

    def compile_contract(
        self,
        spec: DashboardSpec,
        model: SemanticModel,
    ) -> CompiledBIContract: ...
```

Реализации переиспользуют pure builders из Superset `form_data`/native filters
и DataLens chart/dataset config. Production `BIAdapter.build()` и новый compiler
должны вызывать одни и те же pure functions; дублирование payload logic запрещено.
Release gate не создаёт datasets/charts/dashboards и не запускает cleanup.

Перед компиляцией gate валидирует каждый поставляемый spec против candidate-модели
тем же `validate_spec`, что и build path перед вызовом BI (инвариант 2,
операторский `raw_sql` разрешён). Spec с ошибками не компилируется и payload'ов
не получает: `bi.contract` — block с `bi.spec_invalid`, evidence называет дашборд
и ошибки валидатора. Валидные дашборды компилируются как прежде.

Валидатор спрашивает spec против модели, а builders отвергают ещё кое-что и говорят
об этом исключением: коллизия алиасов shared source dataset, список там, где оператор
берёт одно значение, значение без canonical form, имя, которого контракт не несёт,
движок без DataLens source type. `ValueError` компиляции spec'а, прошедшего
валидатор, — отказ компиляции, а не конец прогона: дашборд записан в evidence в
список `refused` с одной строкой того, что сказала компиляция, payload'ов не
получает, `bi.contract` — block с `bi.compile_refused`. Остальные дашборды
компилируются. Своего правила о spec'е гейт не держит: что компиляция берёт, то
скомпилировано. Исключение, которое не `ValueError`, отказом не считается и не
ловится.

`TargetCapabilities` **возвращает** compiler, а не принимает (первоначальный
sketch принимал их аргументом): карта viz читается из тех же пиннутых таблиц
адаптера (`VIZ_TYPE`, `VIZ_ID`, `DEGRADED`), а вызывающий, способный передать
capabilities, мог бы объявить поддержку, которой у компилятора нет. Единственный
параметр окружения — `target_version` (версия стенда), он же входит в digest.

Компилируемый контракт намеренно НЕ содержит три вещи, и каждая названа явно, а не
обнаруживается постфактум:

| Не входит | Почему |
|---|---|
| Remote ids datasets/charts | их выдаёт BI на create; контракт использует детерминированные `native_id`-плейсхолдеры, иначе один и тот же вход давал бы разные digest |
| DWH connection payload | несёт пароль: environment binding, не compile artifact (§10.2) |
| Live-measured display scale | `_ru_scale` меряет величину на живом стенде; offline-значения нет — объявляется как `live_measured_display_scale=False` (инвариант 6) |

Payload'ы исключены из dump контракта: контракт несёт content addresses, а байты
уезжают в evidence store блобами (§9.1). Digest артефакта проверяется против
payload, когда payload присутствует, поэтому контракт в памяти не может соврать о
том, что скомпилировал, а прочитанный из evidence — по-прежнему проверяет своё тело.

## 9. Evidence architecture

### 9.1 Канонизация и digest

Manifest канонизируется по JSON Canonicalization Scheme (RFC 8785), затем
хешируется SHA-256. До выбора библиотеки реализация обязана пройти official
test vectors; обычный `json.dumps(sort_keys=True)` не объявляется JCS.

Чтобы избежать неоднозначной number serialization:

- contract decimals хранятся строками;
- non-finite numbers запрещены;
- negative zero отклоняется на границе;
- Unicode не нормализуется неявно;
- bytes хранятся отдельным blob и адресуются digest.

### 9.2 Layout bundle

```text
evidence/<run_id>/
  manifest.json              canonical root metadata
  checks/<check_id>.json     typed check results
  reports/summary.md         derived, never source of truth
  blobs/sha256/<digest>      content-addressed payloads
  restricted/               optional encrypted/raw payload store
```

Public manifest содержит digest и classification restricted payload, но не его
raw contents. Artifact paths строит store, а не пользователь; `..`, absolute
paths и symlink escape запрещены.

Сам каталог `<configured root>/<run_id>` проверяется без следования ссылке:
symlink или Windows junction отвергается до доступа к артефакту, независимо от
цели. Явно заданный configured root остаётся доверенным и может быть ссылкой.
Отказ ОС при проверке run-root сохраняется как `ArtifactRefusalError`;
отсутствующий run по-прежнему создаётся при записи.

`FilesystemArtifactStore.put` пишет каждый файл в уникальный соседний временный файл и
публикует одним `os.replace`. На POSIX и для нового Windows target staging создаётся через
`os.open(..., 0o600)`; при замене существующего файла в Windows — через `CreateFileW` с owner
и DACL target в `SECURITY_ATTRIBUTES`, чтобы права действовали с момента создания staging.
При частичной записи или отказе публикации существующий файл сохраняет байты, отсутствующий
не появляется; временный файл удаляется при успешной очистке, затем запись можно повторить. Права
существующего файла сохраняются (mode bits; в Windows также owner и DACL); в Windows запись
поверх read-only файла получает отказ.
`ArtifactRefusalError.refusal` хранит исходный `OSError`. Гарантия относится к одному файлу,
а не ко всему bundle: созданные родительские каталоги могут остаться, конкурентные изменения
пути, прерывание и отказ очистки находятся вне неё; `fsync` и сохранность после сбоя питания
не обеспечены ([полный контракт](specs/unreadable-inputs.md)).

ID двух видов записей bundle выводятся из ref. Claim эквивалентного результата
(`results.reconcile`, §8.4) — `claim-<slug>-<hex>`, где `<hex>` — полный SHA-256 canonical JSON
массива `[asset id]`; скомпилированный BI payload (§8.5) — `bi-<slug>-<payload id>-<hex>`, где
`<hex>` — тот же хеш массива `[dashboard ref, payload id]`. Slug — ref в нижнем регистре, в котором
каждый символ, кроме латинских букв и цифр ASCII, стал одним `-`; он стоит впереди для чтения в `decision
evidence` (claim иначе не называет свой asset), а различает ID хеш. До verifier 113 ID был одним
slug: claim эквивалентных результатов assets `asset://sales/weekly_margin_by_region` и
`asset://sales/weekly-margin-by-region` или payload скомпилированных дашбордов
`dashboard://weekly_margin@7` и `dashboard://weekly-margin@7` получали один ID, `EvidenceBundle`
отвергал повтор, и прогон после оценки всех шагов кончался traceback с exit 1 — без bundle и без
вердикта. Хеш хранит каждый сегмент и разделитель, пин и границу между ref и payload id и не
зависит ни от payload, ни от соседних ref, ни от их порядка; одинаковые payload двух дашбордов
делят content address под своими ID. Остальные ID bundle (`check-<check id>`, `snapshot-base`,
`report-summary-md`) не выводятся из ref и не менялись; bundle прежних версий читаются со своими
slug-ID. Повтор одного ref в `delivery.dashboards`, чей spec компилируется, давал один ID дважды:
хеш не отличит ref от него самого. С verifier 114 такой повтор отвергает схема продукта (§7.2).

С verifier 129 из ref выводится и третий вид — замыкание формулы dbt ([ADR 0008](adr/0008-dbt-semantic-manifest-external-formulas.md),
п. 11). Рядом со `snapshot-<сторона>` bundle хранит каноническое замыкание каждой метрики dbt,
digest замыкания которой называет binding узла snapshot этой стороны: ID
`closure-<сторона>-<slug>-<hex>` с хешем массива `[dbt ref]`, kind `formula_closure`. Байты —
RFC 8785-форма замыкания, поэтому digest артефакта равен `closure_digest` binding. Две метрики
одного dbt ref делят одно замыкание, одинаковые замыкания двух сторон — один content address.
Артефакт целиком в bundle не кладётся, только замыкание — объекты, которые определяют формулу
(ADR 0008, п. 4). Но замыкание метрики с `filter` или conversion по п. 4 — все метрики и все
semantic models артефакта, то есть весь семантический проект dbt без saved queries. Замыкание —
определение семантического слоя: выражения measures и dimensions, шаблоны фильтров, описания;
строк данных в нём нет. Его classification — `internal`, как у snapshot и BI-payload, и его
отдаёт `decision evidence --artifact` тому, кто читает bundle. Отдельной retention- и
classification-политики для SQL-текста (§10.2) пока нет ни у одного artifact gate; замыкание её не
вводит, а когда она появится, замыкание — её предмет наравне со snapshot. В идентичность прогона
замыкания не входят: snapshot уже адресует их digest. `verify_bundle` — а с ним `evidence.bundle`
(check 83) и `decision evidence` — после проверки hash и размера сверяет замыкания со snapshot
своей стороны. Snapshot читается как JSON и не пересобирается. Все находки — block:

- `evidence.closure_missing` — binding называет замыкание, а bundle его не хранит;
- `evidence.closure_mismatch` — хранимое замыкание хешируется не в тот digest, который
  называют bindings;
- `evidence.closure_unbound` — хранимое замыкание не называет ни один binding;
- `evidence.closure_unverified` — snapshot стороны цел по hash, но в нём нет читаемого
  `graph.metrics` с binding (ref и digest — строки без одиночных суррогатов); замыкания этой
  стороны тогда не проверяются.

Сторону, чей snapshot не прошёл hash, проверка замыканий пропускает: там уже есть
`evidence.digest_mismatch`. Bundle прежних версий замыканий не хранят, их snapshot binding не
несут, и проверка ничего в них не находит. Slug берёт только латинские буквы и цифры ASCII:
имя метрики dbt может содержать букву другого алфавита, а ID bundle — нет. Символ вне ASCII
становится `-` до перевода в нижний регистр, поэтому знак кельвина `K` не превращается в `k`.
Для ASCII-ref slug прежний.

`reports/summary.md` пишет `verification/summary.py` — единственный артефакт в
layout, написанный для человека, а не для машины. «Derived» здесь контракт, а не
оговорка: отчёт пересказывает findings уже оценённых check'ов в порядке, нужном
владельцу (что блокирует релиз → чьи числа задеты → что решает человек → что
прогон НЕ сделал), и не вводит ни одного собственного. Два следствия из того, где
он лежит: он не оценивает `evidence.bundle` (эта проверка судит артефакт, внутрь
которого отчёт запечатан, и решается уже после запечатывания), и в нём нет ни
часов, ни зависящего от словаря порядка — одинаковый вход обязан давать те же
байты, потому что байты входят в content address (§9.1). Строка
`result.no_expectations` намеренно попадает в раздел «что не сделано», а не
теряется среди advisory: гейт, который не сравнил ни одного числа, ничего про
числа не проверил.

Владельцы в разделе impact summary выводятся буквальным текстом: пунктуация
экранируется, управляющие символы отображаются явно. Порядок и разделители списка
сохранены; raw `ProductImpact.owners` и grading не меняются. Это правило не
распространяется автоматически на остальные свободные поля impact.
Отдельно буквальным текстом выводятся `ChartImpact.ref` (без внешних backticks)
и все `ChartGap.subject`. Chart ID не может добавить разметку через эти позиции;
raw refs/subjects, relations, gap codes и grading остаются прежними.
Весь `ChartGap.detail` также выводится буквально независимо от типа гэпа:
имена из SQL не становятся разметкой через пояснение. Исходный detail в evidence
сохраняется. Весь `ProductImpact.detail` также выводится буквально: свободные
timezone/calendar из semantic diff не добавляют инструкции владельцу в summary.
Весь `ChartImpact.detail` выводится буквально для обеих relations: label меры
не становится разметкой через пояснение `computes_metric`. Raw semantic/impact
payload, relations и grading не меняются.
Все `CheckResult.detail` выводятся буквально независимо от check/status: в списках
findings/undone, таблице и Product scope intro. Имена ролей, target и evidence DWH
не добавляют разметку, даже если входят в положительный detail. Pipe экранируется
один раз. Raw findings и grading сохранены; правило касается detail, а не всех
свободных полей summary.
Весь `ProductImpact.subject` также выводится буквально: имя governed-поля не
добавляет разметку через заголовок изменения. Raw subject и привязки impact
сохранены; решение о достижимости продукта выполняется до рендеринга.
Ref продукта в заголовке и refs метрик и дашбордов в строках impact также выводятся
буквально. Грамматика ref (§7.1) допускает `_` и `-`, поэтому валидный `a-_b_-c`
без экранирования читается как курсив: подчёркивания пропадают, а курсив может
склеить соседние refs одного списка. Raw refs, пропуск строки metrics, равной
subject, и grading не меняются. Без `_literal` в summary остаются только машинные
значения и закрытые наборы: коды, check ID, статусы, run ID, digests, timestamp и
версия verifier.

### 9.3 Integrity и подпись

Подпись opt-in: без signing key сохраняется прежний
`integrity=content_hashed`. С `--signing-key` writer загружает unencrypted Ed25519 PKCS#8
PEM по явному пути, подписывает canonical manifest и только после self-verification
выставляет `integrity=signed`. Private key живёт вне Git, evidence и логов; bootstrap
хранит его только на Mac с mode `0600`. KMS и remote signing этим решением не вводятся.

Trust root — не ключ из manifest, а один или несколько pinned Ed25519 public SPKI PEM,
переданных reader'у повторяемым `--trust-key`. `key_id` имеет вид
`sha256:<64 lowercase hex>` и считается от raw 32-byte public key. Несколько ключей дают
overlap-ротацию; старые public keys хранятся весь retention соответствующего evidence.
Signed bundle без подходящего out-of-band ключа получает blocking
`evidence.signature_untrusted`/`evidence.signature_key_untrusted`; artifact из него не
выдаётся.

Signing payload — domain-separated
`auto-bi.io/evidence-manifest/v1 + NUL + RFC8785(manifest)`. В подписанные данные входят
`integrity=signed`, `algorithm=ed25519`, `key_id` и `signed_at`; только
`signature.value` заменён пустой строкой. Ed25519 signature хранится как canonical
unpadded base64url. `signed_at` равен детерминированному `created_at` и является
утверждением подписанта, а не trusted timestamp. Подробности и границы доверия закреплены
в [ADR 0005](adr/0005-ed25519-evidence-trust-root.md).

### 9.4 Lineage

Внутренний graph хранит типизированные edges, достаточные для impact analysis.
Экспорт использует OpenLineage dataset/run model и column-level lineage facets.
Custom facets получают versioned immutable schema URL и префикс `autoBi`, а не
подменяют стандартные поля.

## 10. Security и governance

T-130 распространяет экранирование на генерируемые chart/source/reference SQL и
SQL-фрагменты адаптеров. Тесты проверяют сохранение имён, строк и структуры AST
после чтения sqlglot и приём текста SQL guard; отдельный reader строк проверяет
PostgreSQL при `standard_conforming_strings=on` и `off`. Имена и строки с NUL или
суррогатами отказаны с `SQLRenderRefusal`, подклассом `ValueError`: SQL-шаг сохраняет
advisory `sql.compile_refused`, BI-шаг — `bi.compile_refused` со статусом block.
Точные байты PostgreSQL E-строк с обратной косой чертой и одинарной кавычкой закреплены
в `tests/test_generated_sql_bytes.py`; кавычка записывается как `''`.
Это offline-свидетельство; настройки кодировки
собственного BI-соединения и ограничения длины имён серверов в него не входят.
Superset-фрагменты здесь относятся к существующему ClickHouse-пути.
Точный набор и границы — [generated SQL](specs/generated-sql.md).

Значения в запросах к каталогам `environment_probe.py` записываются строковыми литералами:
ClickHouse удваивает обратные косые черты и одинарные кавычки через `_ch_literal`,
PostgreSQL `_literal` выбирает `E'…'` с обоими удвоениями только при обратной косой черте.
Все три фабрики PostgreSQL-соединений гейта через общий помощник задают драйверу
`client_encoding=UTF8` и `standard_conforming_strings=on`; параметры, сообщённые сервером,
проверяются при подключении, перед каждым явным `execute` или `stream` и перед началом
каждой транзакции. Capture читает результат внутри явной транзакции и там же повторяет
проверку: обнаруживает и локальное изменение, если оно ещё действует после чтения результата.
Результат возвращается после ROLLBACK внешней транзакции и проверки состояния IDLE.
Перед этим ROLLBACK нет отдельной проверки строковых параметров; при закрытом соединении он не отправляется,
ошибка отказа сохраняется. Изменение, внесённое и отменённое внутри одного SQL, не обнаруживается.
Несоответствие закрывает соединение и поднимает ошибку драйвера: следующий явный SQL
не отправляется, результат capture не возвращается; оболочка `ResultCaptureError` прежняя.
В записанных прогонах PostgreSQL 16.15 и 9.4.26 с UTF8/on оба отсутствующих имени с `¥`
сохранились в UTF8-базе; EUC_JP-база отвергла содержащие `¥` вопросы с 22P05, сбор фактов
завершился ошибкой без результата. После `set_config`, сменившего на том же соединении
кодировку или standard strings, следующий вопрос каталога не отправлялся; на `40052f9` он
уходил, и вопрос о наличии отсутствующего имени с `¥` в трёх случаях из четырёх возвращал
чужие строки `pg_tables`. Capture с локальной сменой (`set_config(…, true)`) в тех же
прогонах отказывал с ошибкой сессии, называющей настройку, а EUC_JP-база сама отвергла
LATIN1 (0A000); на `40052f9` и при проверке после autocommit-оператора capture возвращал
строки: `off` и, в UTF8-базе, `é` вместо литерала `Ã©`. Экранирование литералов T-126
не меняет SQL вопросов для имён из букв, цифр и подчёркиваний. С verifier 127 PostgreSQL
заключает обе части имени в relation-аргументах в двойные кавычки, поэтому байты
каталожного SQL обычных имён изменились, а ответы — нет; это закрепляет
`test_ordinary_catalog_sql_bytes` в `tests/test_catalog_literals.py`. Каталожный SQL ClickHouse
для обычных имён не изменился. Правило идентификаторов
COUNT/MAX прежнее; факт отсутствия или отказа чтения возможен только после успешных ранних
вопросов. PostgreSQL разбирает текстовые relation-аргументы функций привилегий отдельно:
`InvalidName` у роли без superuser может возникнуть до вопроса о наличии витрины
([environment readings](specs/environment-readings.md),
[environment access](specs/environment-access.md), `test_catalog_literals.py`,
`test_postgres_sessions.py`, `test_environment_identifiers.py`).

### 10.1 Actor и policy context

Каждый run фиксирует actor id, tenant, roles, policy version и DWH role. Prompt
policy не является security boundary. Row/column/tenant restrictions должны
исполняться DWH role или deterministic query rewrite и проверяться negative
tests.

Cache/reuse key включает actor/tenant/policy context. Cross-tenant result cache
запрещён даже при одинаковом SQL digest.

### 10.2 Data minimization

- Каждый check/skill объявляет необходимый уровень данных.
- По умолчанию сохраняются schema, counts, digests и aggregates.
- Raw rows, SQL text и prompt/message bodies управляются отдельной retention и
  classification policy.
- Existing `SEND_SAMPLES=false` и запрет confidential/restricted samples
  сохраняются.
- GenAI input/output telemetry остаётся opt-in: upstream OpenTelemetry прямо
  предупреждает о PII/sensitive content.

### 10.3 Human authority

- metric и decision product имеют owner;
- verified asset имеет reviewer;
- `needs_review` не преобразуется автоматически в pass;
- action mode в MVP — `disabled`;
- proposal-only connectors появляются после отдельного approval/idempotency ADR.

### 10.4 Основные угрозы

| Угроза | Контроль |
|---|---|
| Hallucinated formula/join | governed refs + strict semantic validation |
| Evidence-less narrative | referential-integrity gate |
| Permission leak | actor-bound DWH execution + adversarial fixtures |
| Stale source | snapshot timestamp/version + freshness gate |
| Partial result accepted as full | explicit completeness marker |
| Evidence tampering | RFC 8785 digest + opt-in Ed25519 signature against pinned out-of-band public keys |
| Signing key compromise | private key outside Git/evidence/logs, Mac mode `0600`, explicit path, key rotation |
| Path traversal/artifact overwrite | store-owned paths + confinement |
| BI side effects during CI gate | pure compiler port; no `build()` |
| External schema drift | version pin + conformance fixtures + gap report |
| Duplicate later action | typed idempotency key + postcondition ledger |

## 11. Persistence и execution evolution

### 11.1 MVP

- Decision products и metric contracts — Git-tracked YAML/JSON.
- Обход validated contract paths включает `.yaml`, `.yml` и `.json`, в том числе
  во вложенных каталогах. Для всех используется существующий YAML-compatible loader
  и одинаковые schema/cross-contract checks; битые и дублированные JSON не пропускаются.
  Каждый найденный файл с таким suffix проверяется как контракт: JSON другого назначения
  (`{}`, `{"kind": "Other"}`) блокирует как `contract.unknown_kind`, поэтому его держат вне
  переданных paths. Каталог с таким suffix (`archive.json/`, `old.yaml/`) обходится, а не
  читается как контракт; путь, на который файловая система не даёт посмотреть, читается, и
  отказ называет чтение. Файл читается один раз, сколько бы переданных paths до него ни
  доходили (каталог и файл в нём, одно написание через `./` или в другом регистре, ссылка):
  его узнаёт идентичность файловой системы — устройство и номер файла, — а из текстов пути
  один файл называет только равный (путь без идентичности, как именованный поток NTFS, — им);
  копия с равными байтами — второй файл, и повтор id остаётся `contract.duplicate_id`
  ([contract files once](specs/contract-files-once.md), verifier 116). Переданные paths
  обходятся в данном порядке, а то, что держит каталог, — в порядке путей, имя за именем по
  code point с регистром, одинаково на любой ОС. До verifier 121 issue файла называл его путём
  через `/` ([validation report paths](specs/validation-report-paths.md), verifier 118–120);
  с verifier 121 — местом validated path и именами под ним
  ([validated path names](specs/validated-path-names.md)).
  Каталог `metrics/` semantic ref этот обход
  не затрагивает: snapshot по-прежнему читает в нём только `.yaml`/`.yml`, и JSON рядом
  с ними не меняет ни graph, ни digests.
- VQR — Git-tracked fixtures с review metadata.
- Verify — synchronous one-shot CLI.
- Evidence — filesystem `ArtifactStore` с atomic temp-write + rename.
- Existing SQLite schema v9 не меняется в первом contract slice.
- Один process/worker; remote mutation отсутствует.

### 11.2 Pilot

Первый локальный контракт `RunRepository.list_runs()` реализован в
`auto_bi/decision/runs.py` (T-106): `decision runs <evidence-root> [--json]`
читает только manifests непосредственных run-каталогов, по имени каталога.
Строка содержит адресующий `run_id`, `manifest_run_id`, `product_ref`, `created_at`,
`manifest_digest` прочитанных байтов и `integrity_checked=false`. Manifest читается
один раз через `FilesystemArtifactStore`; payload hashes и подпись не проверяются.
Это discovery, не verdict: выбранный bundle проверяет `decision evidence --run …`.
Пустой root даёт пустой список; каталоги без manifest пропускаются. Невалидный или
нечитаемый manifest, перенаправленный sealed run и недоступный root дают exit 2
без частичного stdout. Каталог ничего не записывает и не ведёт индекс.

До добавления PostgreSQL вводятся ports `ProductRepository`, `RunRepository`,
`JobStore`, `ArtifactStore` и `Outbox`. Pilot backend может использовать:

- PostgreSQL для registry, runs, leases, approvals и outbox;
- filesystem/S3-compatible object store для больших artifacts;
- `SELECT ... FOR UPDATE SKIP LOCKED` только после lease/CAS tests;
- отдельные API и worker processes.

Redis/Kafka не добавляются без измеренного contention/throughput requirement.

## 12. Interfaces и совместимость

### 12.1 CLI

Первый surface:

```text
auto_bi decision validate <product.yaml>
auto_bi decision verify <product.yaml> --base <ref> --candidate <ref> --evidence <dir>
        [--signing-key <private.pem>]
auto_bi decision evidence <run-or-path> [--trust-key <public.pem>]...
auto_bi decision investigate <plan.yaml> --results <result.yaml> ... --output <dir>
```

Exit codes стабильны и различают verdict и runtime error. Значения зафиксированы
contract-тестом `tests/test_decision_cli.py::test_exit_code_contract_is_stable`
и реализованы в `auto_bi/verification/model.py`:

| Код | Значение |
|---|---|
| 0 | `pass` / `pass_with_advisory` — ничто не блокирует релиз |
| 2 | runtime или usage error (то же, что у argparse и v1 CLI) |
| 3 | `needs_review` — нужен человек, автоматического вердикта нет |
| 4 | `block` — изменение не должно уехать в текущем виде |

`1` намеренно не используется: это код необработанного исключения, и падение не
должно выглядеть как вынесенный verdict (инвариант 8). Прогон, который не нашёл
ни одного decision product, завершается `2`, а не «pass».

Ответ decision-команды печатается в любой поток. Символ, для которого у кодировки потока
нет формы (вывод перенаправлен под cp1252, `PYTHONIOENCODING=ascii`, одиночный суррогат в
пути под UTF-8), прежде кончал команду `UnicodeEncodeError` и кодом `1` — после вынесенного
вердикта и записанного bundle. Теперь строка печатается с backslash-escape на месте такого
символа, JSON-ответ `--json` — целиком в ASCII с escape самого JSON (читатель JSON получает
тот же документ), а exit code остаётся вердиктом. Payload артефакта (`decision evidence
--artifact`) печатается как есть или не печатается вовсе: payload — это evidence, и с
escape внутри это другой текст; отказ — exit `2` и адрес файла в bundle
([спека](specs/unencodable-output.md)).

Справка верхнего и вложенных CLI parser имеет такую же узкую защиту от
`UnicodeEncodeError`: неподдерживаемый символ получает backslash-escape в кодировке
потока (ASCII, если она не названа), exit остаётся `0`. `print_help` сохраняет
форматирование и не перенастраивает потоки. Другие ошибки записи справки,
включая `OSError`/`BrokenPipeError`, пробрасываются; стандартный argparse их подавлял.

Ошибки аргументов, usage и version также получают encoding fallback: strict stderr
вызывающего приложения больше не превращает ошибочный Unicode-аргумент в traceback.
Выход ошибки остаётся `2`, форматирование и направления вывода сохраняются. Для этих
сообщений действует выбор потока argparse (`file or sys.stderr`) и его подавление
`AttributeError`/`OSError` при обеих попытках записи. Обработчики команд, JSON, payload
и версии evidence не меняются. Обычный stderr Python уже использует backslash-escape;
этот контракт покрывает также явно строгие потоки вызывающей стороны (T-72).

Файл контракта, который команда не может прочитать, — finding об этом файле, а не
падение: в validated paths это `contract.unreadable`, среди контрактов semantic ref —
`gap.contract_invalid`, оба block, и exit code команды остаётся вердиктом. Так же
читается документ, который PyYAML разбирает, но не может построить: дата, которой
нет, целое длиннее предела интерпретатора, явный `!!bool` или `!!timestamp` с чужим
значением, вложенность глубже стека. Контракт, чья `metadata` не mapping, —
`contract.invalid` под именем файла
([files a command cannot read](specs/unreadable-inputs.md)).

Вход прогона, без которого грейдить нечего, — не finding, а usage error. Это
`model.yaml` base или candidate ref, dashboard spec, verified asset и recorded results
у `decision verify`, verified assets и `model.yaml` candidate ref у `decision capture`.
Файл, который не открывается, не является UTF-8, который PyYAML отвергает или не может
построить, команда называет одной строкой — `error: cannot read <файл>: <класс>`, с
позицией там, где PyYAML её даёт, и с тем, что сказал интерпретатор, там, где документ
не построился, — и выходит с `2`, ничего не оценив, не спросив у движка и не записав.
Строка печатается и не запечатывается, поэтому, в отличие от finding, может цитировать
файл. Ref, чьи файлы прочитаны и приняты схемами, но держат значение, с которым его граф
не строится или не адресуется, — `error: cannot load semantic ref <ref>: …`: какой файл
держал значение, отказ не знает, и `model.yaml` в нём не обвиняется.
Вход прогона, который прочитан и не принят своей схемой, — тоже одна строка: `error:
<файл> is not a valid semantic model: <место>: <причина>; …` (так же `DashboardSpec` и
`verified asset`) — первые три отказа схемы без значений и ссылок, остальные сосчитаны,
как у входов `investigate`. Recorded result назван ключом, под которым его держит файл:
`<файл> holds an invalid recorded result for <ключ>: …`, и первый отвергнутый результат
кончает чтение. После проверки схем всех результатов каждый ключ должен точно совпасть
с `metadata.id` в полном переданном asset repository, до фильтрации по продукту.
Неизвестный ключ — usage error с exit 2 до probe/evidence; известные assets других
продуктов допустимы, отсутствующие ответы сохраняют прежний grading
([recorded result keys](specs/recorded-result-keys.md)).
Отказ схемы, под которую не написан ни один файл ref, сказан о ref вместе
с её именем: `cannot load semantic ref <ref>: not a valid <схема>: …`
([files a command cannot read](specs/unreadable-inputs.md), шестое требование).
`NativeModelSource.snapshot` требует YAML-mapping без подмены ложных значений на `{}`:
пустой файл, комментарии, null, scalar или sequence отклоняются одинаково в base/candidate
у `verify` и в candidate у `capture`, до gate и запросов движку. Явный `{}` остаётся
допустимой пустой моделью; v1-загрузчик `SemanticModel.load` этим правилом не изменяется.
Так же кончается прогон, чей evidence-каталог не принимает bundle: store отвечает
своей ошибкой на отказ файловой системы, команда — `error: cannot write the evidence
bundle under <каталог>: …`. Manifest пишется последним, поэтому записанное до отказа
bundle не является, и повтор после устранения причины даёт тот же bundle.

То, что файловая система отказалась перечислить или показать, — не то, чего нет.
`Path.rglob` читает каталог, который не может перечислить, как пустой, а с Python 3.14
`Path.exists`, `Path.is_file` и `Path.is_dir` отвечают `False` на любой отказ, поэтому
`decision validate`, `decision verify` и `decision capture` спрашивают операционную
систему сами (`auto_bi/filesystem.py`): «нет» — только ответ системы о пути, которого нет.
Каталог под validated paths, который не перечисляется, и validated-путь, на который
нельзя посмотреть, — `contract.unreadable` (`cannot list directory: <класс>`, `cannot
look at path: <класс>`), block: отчёт валидации отвечает за каждый файл под своими
путями. Каталог metrics semantic ref или каталог под путём assets, который не
перечисляется, и вход прогона, на который нельзя посмотреть, — usage error `error:
cannot read <путь>: <класс>`. Когда среди прочитанного нет продукта, `decision verify`
называет пути, которые прочитать не удалось.

Так же читается evidence. Файловый store, `decision evidence` и гейт, который перечитывает
записанный bundle, спрашивают систему сами — взгляд на symlink в их числе. Store отличает
отказ файловой системы от собственного ответа классом: `ArtifactRefusalError` держит то,
что подняла система (`refusal`, оно называет путь), а `ArtifactStoreError` остаётся ответом
store — артефакта нет, на пути symlink, путь выходит из прогона. Артефакт — обычный файл:
путь, под которым каталог или ничего, артефакта не держит и не открывается. `verify_bundle`
оценивает только отсутствие (`evidence.manifest_missing`, `evidence.artifact_missing`), а
отказ поднимает как есть: manifest или артефакт, на который нельзя посмотреть или который
нельзя прочитать, — не тот, которого нет. `decision evidence` отвечает на отказ usage error
`error: cannot read <путь>: <класс>` и кодом `2`, без вердикта — текстом, с `--json` и с
`--artifact`: вердикт над тем, что удалось прочитать, был бы вердиктом о bundle, который
никто не прочитал. Каталог под evidence-путём, в который нельзя заглянуть, не пропускается:
в нём может лежать названный прогон или второй, и команда просит назвать run через `--run`.
Гейт, которому отказано в повторном чтении только что записанного bundle, не сообщает его
ни verified, ни invalid: `error: cannot read back the evidence bundle under <каталог>: …`,
код `2`; bundle остаётся записанным, и читатель, которому чтение разрешено, его верифицирует
([files a command cannot read](specs/unreadable-inputs.md), восьмое требование).

YAML-файл, чей double-quoted scalar называет escape-последовательностью суррогат
(U+D800–U+DFFF), не читается. Сканер PyYAML строит из такого escape строку, у которой нет
ни UTF-8-формы, ни формы в canonical JSON, и что с ней будет, прежде решал следующий
читатель: схема её принимала или отвергала, digest не мог её записать, отчёт с ней не
печатался. Общий загрузчик decision-команд (`auto_bi/yaml_document.py`) отвергает документ
до того, как из него что-либо построено: `SurrogateEscapeError` с позицией начала скаляра.
Каждый читатель отвечает как на текст, который отвергает сам PyYAML: `contract.unreadable`
под validated paths, `gap.contract_invalid` для metric contract semantic ref, `error: cannot
read <файл>: SurrogateEscapeError at line <n>, column <m>` для входа прогона и входа
`investigate`. Пара escape, которую JSON читает как один символ вне BMP, отвергается так
же: загрузчик ничего не склеивает, как не склеивает PyYAML, а libyaml такой escape не
принимает вовсе. Слои за загрузчиком — схемы, граф ref, identity прогона — свой ответ на
такую строку сохраняют: её по-прежнему может подать читатель, который не этот загрузчик
([files a command cannot read](specs/unreadable-inputs.md), седьмое требование).

Реализовано:

```text
auto_bi decision validate <paths…> [--json]
auto_bi decision capture <assets> --candidate <ref> --dwh <engine> --output <new-file>
        [--asset <id>] [--environment <ref>] [--captured-at <ts>]
        [--candidate-semantic-manifest <json> [--candidate-dbt-database <name>]]
auto_bi decision verify <paths…> --base <ref> --candidate <ref> --evidence <dir>
        [--base-semantic-manifest <json> [--base-dbt-database <name>]]
        [--candidate-semantic-manifest <json> [--candidate-dbt-database <name>]]
        [--dashboards <dir>] [--assets <path>] [--results <file>]
        [--product <id>] [--environment <ref>] [--created-at <ts>]
        [--signing-key <private.pem>] [--json]
        [--pr-comment <file>] [--html-report <file>]
auto_bi decision evidence <run-or-path> [--run <id>] [--artifact <id>]
        [--expect-digest <sha256:…>] [--trust-key <public.pem>]... [--json]
auto_bi decision report <run-or-path> --output <file> [--run <id>]
        [--expect-digest <sha256:…>] [--trust-key <public.pem>]...
auto_bi decision investigate <plan.yaml> --results <result.yaml> [<result.yaml> ...]
        --output <new-dir>
auto_bi decision pin <semantic_manifest.json> [<dbt metric> ...] [--json]
```

`validate` — offline cross-contract проверка (продукты ↔ metric contracts).
`capture` — отдельная read-only IO-команда §8.4.1: исполняет reviewed SQL ровно одного
asset'а и создаёт новый gate-ready result с attestation; существующий output не
перезаписывается. Ошибка контракта, подключения или запроса завершается операционным кодом
`2`, а не становится verdict гейта.
Артефакт dbt (`--<сторона>-semantic-manifest`) и его база (`--<сторона>-dbt-database`) —
у каждой стороны свои ([ADR 0008](adr/0008-dbt-semantic-manifest-external-formulas.md), п. 11).
`capture` и `verify` читают сторону одним загрузчиком: snapshot и замыкания — из одного
чтения байтов артефакта. Когда контракт стороны берёт формулу из dbt, а артефакт не дан,
команда останавливается usage error (exit 2) до gate и до запроса к движку; ошибка называет
метрики и опцию. База без артефакта — тоже usage error. Артефакт без dbt-контрактов
допустим: его байты входят в source digest, граф тот же. `pin` печатает пин каждой метрики
артефакта, которую назвали (без имён — всех, по имени): `sha256:` RFC 8785-формы её
замыкания, то есть значение `external.source_revision`. Артефакт читается тем же строгим
reader, что у gate. Каждая проблема отвергнутого артефакта и метрика, которой в нём нет,
дают exit 2. `--json` печатает `artifact_digest`, `schema_version` и `pins`.
`verify` — полный гейт §8.2 для ОДНОГО продукта: один run = один продукт, потому
что и idempotency key, и evidence bundle называют один `product_ref`. Когда в путях нет
продукта, который прогон должен взять, usage error (exit 2) говорит и почему, насколько это
известно из прочитанного: файлы продуктов, отвергнутых схемой, — с `--product` только этого id
([schema-refused products](specs/schema-refused-products.md)), и пути, которые не прочитаны
([files a command cannot read](specs/unreadable-inputs.md)). Причина печатается и не хранится:
report и bundle те же. Каждый такой путь записан, как путь отвергнутого продукта: в кавычках
Python, если в нём есть непечатаемый символ.
Строка, которой останавливается `verify`, `capture`, `evidence`, `investigate` или `runs`, —
одна: символ, который `str.isprintable` не считает печатным (перевод строки, ESC, U+2028,
одиночный surrogate), записан escape-последовательностью Python, остальное — как есть, и
обратная косая черта остаётся одной. Меняется напечатанная строка, а в тексте исключения —
только запись непрочитанных путей; остальной текст исключения, report и bundle прежние
([one-line errors](specs/one-line-errors.md)). Так же записан отказ самого argparse у `decision`
и его команд — аргумент, которого команда не берёт, опция, которую нельзя отличить, опция до
`decision`; над строкой — прежние строки usage, exit 2. Команды v1 — как у argparse. Так же
записана строка текстового ответа `validate`, `verify`, `evidence` и `runs`, которая называет
прочитанное ([one-line answers](specs/one-line-answers.md)); `--json` передаёт возвращённый
документ. С verifier 121 имя файла в validation report — место validated path и имена под ним
в обоих видах ответа (`$1/notes/x.yaml`); экранирование строки само report не меняет.
`evidence` — чтение уже написанного bundle: пересчёт каждого content address,
список claim'ов и артефактов, при `--artifact` — сам payload. Оба пути используют одну
проверку корневого manifest: модель, привязка `run_id`, канонические байты и подпись.
Если manifest называет другой run, `--artifact` возвращает ошибку `evidence.run_id_mismatch`
с обоими ID, код `2` и пустой stdout, даже при подлинной подписи и совпавшем digest;
обычная инспекция сохраняет finding `evidence.run_id_mismatch` уровня `review`.
Та же привязка действует для unsigned bundle и чтения без expected digest. Отказы по
findings привязки run и подписи: `<code>: <detail>` для каждого, соединённые `; `;
CLI пишет `error: <message>` в stderr, возвращает `2` с пустым stdout.
Неканоническое написание manifest допускает выдачу payload с expected digest или без него
после проверки модели, привязки run, подписи и переданного digest, не снимая иных
отказов корневого manifest; обычная инспекция по-прежнему сообщает
`evidence.manifest_not_canonical`. Для signed bundle
повторяемый `--trust-key` задаёт out-of-band trust root; без совпавшего public key
inspection блокируется, а artifact не выдаётся. Его вердикт про целостность и
аутентичность, а не про релиз: целый bundle с вердиктом `block` внутри — это рабочий
bundle, и команда выходит с `0`. `restricted`-payload не печатается никогда (§10.2), а
артефакт, который больше не хешируется в свой адрес, не выдаётся вовсе — это уже не то,
на чём принималось решение.

`report` — статический HTML-отчёт одного bundle для того, кто открывает прогон, чтобы его
прочитать ([ADR 0013](adr/0013-entry-points-to-proven-path.md), п. E7;
[run report](specs/run-report.md)). Отчёт строится только из bundle, на котором `evidence` с
теми же `--run`, `--expect-digest` и `--trust-key` выходит с `0`; иначе отчёта нет, файл по
`--output` остаётся прежним, а код выхода — тот же, что у `evidence` (4, 3 или 2). После
инспекции каждый показываемый payload читается один раз и сверяется со своим адресом: payload,
изменившийся между проверкой и чтением, — exit 2. `restricted`-payload отчёт не читает и не
показывает. Отчёт — производный вид, а не evidence: он не пишется в каталог evidence
(`--output` внутри него, в том числе через ссылку или в другом регистре, а также ссылка внутри
него, куда бы она ни вела, отвергается до чтения bundle) и ничего в bundle не меняет. HTML без
скриптов и внешних ресурсов: теги и атрибуты — из фиксированных списков, каждое значение из
bundle — текстовый узел, непечатаемый
символ записан escape-последовательностью Python (перевод строки и табуляция в тексте
payload'а и в строке JSON сохраняются как есть), а обратная косая — удвоенной, так что
написание обратимо. JSON показывается без потерь: пары объекта в порядке записи, число — как
записано; вложенность глубже 64 и невалидный JSON — текстом; текст или JSON не в UTF-8 не
показывается; текст или JSON в UTF-8 больше 256 KiB назван digest'ом и командой
`evidence --artifact`. Тот же bundle даёт те же байты в любом каталоге — в пределах одной
версии Python: печатность символа берётся из её Unicode-базы.
`verify --html-report <file>` пишет тот же отчёт своего прогона — байт в байт то, что `report`
пишет об этом bundle, прочитанном обратно под digest'ом прогона и ключом подписи; вердикт на
запись не влияет, stdout с флагом и без него один и тот же. Путь отклоняется до прогона по
правилу `--output`, а также когда называет файл `--pr-comment` (имена — без регистра и без
хвостовых точек и пробелов) или пуст. Оба текста строятся до записи, отчёт пишется первым: отчёт,
который не строится или не записался, даёт exit 2 и комментарий «no verdict». Action прикладывает
отчёт артефактом `auto-bi-gate-report-<run id>-<hex digest'а bundle>` при входе
`html-report: true`; по умолчанию вход выключен: отчёт несёт `internal`- и
`confidential`-payload'ы, а артефакт читает каждый, кто читает репозиторий.

`investigate` — внутренний offline alpha. Команда принимает один strict plan и ровно
по одному `CanonicalMetricResult` для каждой метрики declared steps. Порядок входных
файлов не влияет на bytes. Application исполняет только четыре version-pinned pure skill,
а causal claim запрещают и тип `Claim`, и brief validator. `data_health` — версия 1,
`period_variance`, `contribution_decomposition`, `concentration_shift` — 2. План объявляет
версию каждого шага; другая версия делает план невалидным (exit `2`), brief отказывается
от output другой версии. Суммы и разности supplied decimal strings вычисляются
точно при любой длине, без потери цифр; отношения сохраняют шесть знаков, rounding —
`HALF_EVEN`. Output и его digest зависят только от шага и canonical result, а не от
decimal context вызывающего потока, порядка строк или длины значения. `data_health`
сравнивает возраст с объявленным окном в точных целых числах и читает окно тем же
`duration_seconds`, что release gate. Output-каталог должен быть
новым и содержать ровно canonical `plan.json`, canonical `results.json`, typed
`brief.json` и deterministic `brief.md`; trust brief всегда `exploratory`, а human
acceptance — `not measured`.

С T-99 `compile_brief` сопоставляет параметры готового output с объявленным шагом:
`dimension` для contribution/concentration должна совпадать с единственным измерением
шага, а `top_n` concentration — с `step.top_n`. Несовпадение вызывает
`BriefCompilationError` до создания brief. Одного совпадения step id, metric ref,
skill, версии и kind недостаточно: результат другой группировки или другого top-N
не может получить digest целевого плана. GAP этих параметров не содержит и сохраняет
прежнюю обработку. Проверка не подтверждает арифметическую достоверность произвольного
output; штатный application сам исполняет объявленный шаг. Соответствующие outputs,
успешные bytes/digests и версии skill/verifier/check не меняются.

`concentration_shift` требует неотрицательности каждой исходной строки canonical
result: положительная сумма категории не компенсирует отрицательное значение
на другом grain. С T-81 такой вход даёт `method.negative_value` GAP без concentration
claims; приоритет прежних input/additivity/group gaps сохранён. Variance и contribution
по-прежнему допускают отрицательные значения. Версия skill остаётся 2: формулы,
округление и outputs на входах в допустимом домене метода не менялись. Сохранённые
outputs читаются как раньше; новые результаты для ранее ошибочно принятого входа
меняются. Проверки — [T-81](reviews/DECISIONOPS_CONCENTRATION_DOMAIN_CHECKS_2026-10-22.md).

Evidence ID в brief — `result-<hex>`, где `<hex>` — полный SHA-256 canonical JSON
массива `[step_id, metric_ref]`. Границы сегментов metric ref, его версия и граница
между шагом и метрикой сохраняются; ID не зависит от соседних outputs или порядка
их поступления. Claims и blocks ссылаются на тот же ID; Markdown рядом с evidence
явно называет `step_id` и полный `metric_ref` соответствующего output. С T-76 это заменяет
неоднозначное соединение имён дефисами: новые `brief.json`/`brief.md` и digest brief
меняются также для прежних входов. `plan.json`, `results.json`, skill-output digests
и версии verifier/check остаются прежними; уже сохранённые brief читаются как раньше.

С T-78 Markdown-рендерер показывает category/unit как буквальный текст в variance-
и contribution-блоках компилятора: ASCII-пунктуация экранируется по CommonMark,
непечатаемые символы отображаются видимыми escape-последовательностями. Значения
не создают заголовки, ссылки или HTML; сформированные программой списки сохраняются.
Обработка применяется, только если блок ссылается на один output нужного типа и
его body точно совпадает с исходным шаблоном. Произвольный body и неоднозначная
привязка сохраняют прежнее отображение; это не общий sanitizer Markdown.
Raw body, Claim, evidence, JSON bytes/digests и causal policy остаются прежними.
Изменяется только `brief.md` для значений, требующих экранирования; обычный fixture
сохраняет все четыре payload. Прежние compiler-produced brief получают ту же
защиту при новом рендеринге, включая старые evidence ID. Уже записанные Markdown-
файлы автоматически не переписываются. Версии skill/verifier/check не меняются.

С T-79 те же правила рендеринга применяются к detail GAP компилятора: один связанный
`InvestigationGap` и body, точно совпадающий с исходным шаблоном. Detail отображается
буквально, код GAP сохраняет code span. Это защищает в том числе свободное имя dimension
в `input.null_dimension`. Экранируется весь detail, поэтому меняется Markdown и у GAP
с обычной пунктуацией. Raw body/detail, canonical JSON/digests и causal policy прежние;
custom body и неоднозначная связь не обрабатываются. Старый brief получает защиту при
повторном рендеринге, включая legacy ID; сохранённый Markdown не переписывается.

С T-97 так же выводится заголовок GAP компилятора `Gap: {step_id}`: один связанный
`InvestigationGap` и title, точно совпадающий с шаблоном. Грамматика step id допускает
`_` между `-` или `.` и буквой, и CommonMark показывал `null-_dimension_-check` курсивом
без подчёркиваний. Экранируется весь step id: байты заголовка меняются у любого step id
с `_`, `-` или `.`, видимый текст — только там, где раньше возникало выделение. Title
сверяется с шаблоном отдельно от body: custom body не отключает экранирование заголовка.
Raw title, canonical JSON/digests и causal policy прежние; custom title и неоднозначная
связь не обрабатываются; старый brief защищён при повторном рендеринге, включая legacy ID.

Application сначала строит все четыре payload, затем пишет их в уникальный временный
каталог рядом с output и публикует весь каталог одним `os.rename`. При обычном отказе
записи или публикации временный каталог удаляется; повторный запуск с тем же output
возможен. Отказ кодирования output-пути (`UnicodeEncodeError`) при подготовке, записи
или публикации проходит ту же обработку: exit 2, диагностика называет путь и класс
без текста исключения; непечатаемые символы пути экранируются. При успешной очистке
исходная ошибка сохраняется прямой причиной, при отказе очистки — её ошибка.
Читаемые Unicode-пути сохраняют поведение и байты артефактов. Существующий output,
включая symlink, отвергается до записи и ещё раз перед
публикацией. На POSIX опубликованный каталог получает права временного каталога
`0700` с учётом umask. Это атомарная видимость полного набора, но не гарантия
сохранности после сбоя питания. Писатели на один output не координируются: пустой
каталог, созданный конкурентом после последней проверки, может быть заменён на POSIX;
замена родительских путей также вне этого контракта. При отказе очистки временный
каталог может остаться, с отдельной диагностикой; аварийное завершение и прерывание
процесса не выполняют очистку ([контракт](specs/unreadable-inputs.md)).

План фиксирует `max_queries=0`. Missing/duplicate metric, scope/budget stop, runtime
budget или claim budget завершают команду кодом `2` до создания каталога. Неоднозначный
или unsupported аналитический вход даёт evidence-backed gap без factual claim. Ни один
путь `investigate` не создаёт DWH/BI client и не вызывает remote mutation.

Runtime budget проверяется между этапами: перед каждым skill, после него и после
компиляции brief. Отсчёт начинается после индексации canonical inputs; elapsed ровно
`max_runtime_ms` разрешён, превышение на 1 нс останавливает application до публикации
артефактов. Это проверки границ этапов, а не прерывание работающего skill или compiler.
Загрузка YAML, подготовка payload и запись файлов в этот бюджет не входят.
T-100 закрепляет существующее поведение детерминированными тестами CLI, без sleep.

С T-98 CLI отображает непечатаемые символы в сообщении `OfflineInvestigationError`
видимыми escape-последовательностями (`\n`, `\r`, `\x1b`, `\u2028` и т. п.).
Например, отсутствующее измерение с переводом строки в имени больше не добавляет
вторую строку диагностики остановки scope policy. Обычный Unicode и пробелы сохраняются;
исходные domain error, GAP detail, решения policy и байты evidence не меняются.
Преобразование ограничено stderr отказов `investigate`, общий `_say` прежний.

Если подставленные в brief значения (например, название категории `Cause` или unit
со словом `because`) нарушают существующий запрет причинных формулировок, компилятор
возвращает `BriefCompilationError`, application — `OfflineInvestigationError`, а CLI —
exit `2` и одну строку с фиксированной причиной без входных значений. Output и его
отсутствующий parent не создаются. Это перевод только ошибки causal-wording policy;
прочие ошибки валидации и неожиданные исключения пробрасываются. Сам запрет, входная
схема, bytes успешных артефактов и версии skill/verifier/check сохраняются.

Вход `investigate`, который команда не может прочитать или принять, называется одной
строкой, как вход прогона гейта. `error: cannot read <файл>: <класс>` — файл не
открывается, его имя не кодируется файловой системой (`UnicodeEncodeError`), он не является
UTF-8, отвергнут PyYAML или не построен. `error: <файл> is not a
valid <kind>: <место>: <причина>; …` — файл прочитан, и схема `InvestigationPlan` или
`CanonicalMetricResult` его не принимает: первые три отказа схемы без значений и ссылок,
остальные сосчитаны. План читается первым, результаты — в порядке передачи; первый
отвергнутый вход кончает команду кодом `2` до создания каталога. Одиночный суррогат в
`unit` результата и в имени dimension его строки отвергает схема: у canonical JSON для
него нет формы ([files a command cannot read](specs/unreadable-inputs.md), пятое
требование).

Формат входов release gate, которые читает `decision/use_cases.py`:

| Вход | Форма |
|---|---|
| semantic ref (`--base`/`--candidate`) | каталог с `model.yaml` и необязательным `metrics/` |
| артефакт dbt (`--base-semantic-manifest`/`--candidate-semantic-manifest`) | `semantic_manifest.json`, который пишет `dbt parse` (ADR 0008) |
| dashboard spec | `<segment>/…/<segment>@<version>.yaml` — каждый сегмент ref, кроме последнего, — каталог, имя файла несёт последний сегмент и пин |
| verified assets | файл или каталог YAML (`VerifiedAsset`) |
| recorded results | `{asset id: ResultSet}` **или** `{asset id: {result, attestation}}` |

Без пина в имени файла продукт с `@7` молча подхватил бы вёрстку `@8`, без каталогов один
ref взял бы вёрстку другого. До verifier 112 файл назывался по последнему
сегменту, и `dashboard://ops/weekly_margin@7` читал `weekly_margin@7.yaml` — вёрстку
`dashboard://sales/weekly_margin@7` или `dashboard://weekly_margin@7`: `bi.contract`
компилировал её как spec ops-дашборда, chart impact читал её плитки, а отсутствующий spec
проходил как `bi.compiled` вместо review `bi.spec_missing`. Теперь читается только файл
полного ref (`sales/weekly_margin@7.yaml`); суффиксы — `.yaml`, `.yml`, `.json` в этом
порядке; файла нет — `bi.spec_missing`, как и для ref из одного сегмента. Сегмент ref —
строчные буквы, цифры, `_` и `-`, поэтому текст пути не выходит из каталога и два ref не
дают один путь. Ссылки при этом читаются насквозь, как при любом взгляде на вход: symlink
или junction под каталогом может увести путь ref наружу или к файлу другого ref, hard link
даёт двум ref один файл ([dashboard spec paths](specs/dashboard-spec-paths.md)).

Обе формы recorded results валидны, и какая перед ним — `use_cases.py` читает из самого
документа, а не из флага: у `ResultSet` нет ключа `result`, поэтому различение — факт про
документ, а не догадка про намерение. Голая форма остаётся читаемой, потому что файл,
написанный до появления attestation, — по-прежнему годный вход; гейт оценивает его как
`provenance.unattested`, а не отказывается читать (§8.4.1).

`--created-at` задаётся явно, когда прогон должен быть байт-в-байт
воспроизводимым: часы внутри content-addressed артефакта делают одинаковый вход
разным bundle каждый раз.

То, что прогон не читает из файла, а заявляет о себе сам, — момент (`--created-at`,
`--captured-at`) и окружение (`--environment`; у capture ещё настроенный пользователь
движка) — use case проверяет первым: до взгляда на любой путь, до чтения, до соединения
с движком и до записи. Момент — `Timestamp`, тот же скаляр, что несут manifest и
attestation; окружение — текст без одиночного суррогата. Иначе — usage error в одну
строку, которая не цитирует переданное. Причина порядка: значение, для которого у
evidence нет формы, не должно стоить ни запроса к движку, ни оценённых проверок без
bundle ([спека](specs/stated-run-facts.md)).

Движок `--dwh`, которому прогон задаёт вопросы §8.2 шага 7, спрашивается через порт
`EnvironmentProbe`. Команда строит пробу из настроек, но сессию проба открывает, только когда
её спрашивают, а use case спрашивает последним — после заявленных фактов и после чтения всех
входов; прогон, отвергнутый раньше, не открывает сессии. То, что поднял драйвер, пока проба
спрашивала, — отказ соединения, потерянная сессия, вопрос, на котором движок упал, — проба
поднимает как `EnvironmentProbeError` порта, и use case кончает прогон usage error в одну
строку `cannot ask <engine> at <host>:<port>/<database>: <класс>: <что сказал драйвер>`:
exit 2, без каталога evidence. Отказ движка («не для вас», «нет такого объекта») остаётся
фактом окружения, который гейт оценивает; прочие ошибки пробрасываются, кроме локальных
отказов quoting и SQL guard, описанных ниже.
clickhouse_connect предупреждает о каждом неудавшемся запросе в свой логгер, а ни одна
команда `decision` logging не настраивает, и `logging.lastResort` печатал предупреждение в
stderr над строкой ответа; поэтому `verify` и `capture` с ClickHouse ставят на логгер
`clickhouse_connect` один `NullHandler` до импорта драйвера, а процесс, настроивший logging
сам, получает записи драйвера, как прежде. Причина: движок, до которого прогон не дотянулся, —
ошибка использования, а не дефект гейта, и ответ на неё — строка, а не трассировка драйвера
([спека](specs/unanswered-engine.md)).

Ответ ClickHouse, что reference-запрос уже не подходит к витрине — `47 UNKNOWN_IDENTIFIER`
(колонку удалили или переименовали) или `43 ILLEGAL_TYPE_OF_ARGUMENT` (тип, который функции
запроса не берут), — тоже факт, а не обрыв (S7, verifier 130), но только когда каталог,
уже прочитанный пробой, объясняет код: колонку, которую запрос называет, `dwh.physical` видит
удалённой (для 47) или с другим типом (для 43) — одно сравнение `column_drift` на двоих. Это и
есть дрейф, о котором `dwh.physical` должен сказать, и прогон, кончившийся exit 2, его не сказал
бы. Код сам по себе не отличает дрейф витрины от ошибки запроса гейта или модели, поэтому код,
который каталог не объясняет, по-прежнему кончает прогон, как до S7, — в том числе настоящее
удаление колонки на ClickHouse, когда движок не ответил, что роли можно читать (`dwh.physical`
такую колонку тоже не грейдит). План остаётся без оценки и называет эти колонки, exact SELECT
такого плана не отправляется, `497` exact SELECT'а — отказ. `max()` колонки времени события,
ответивший 43/47, переспрашивается одним `count()`, и строки остаются посчитанными без даты,
только если дрейф этой колонки объясняет код. Evidence несёт код и имя, без текста сервера с
версией и URL. Остальные коды по-прежнему ошибка прогона. Найдено живым тестом на
ClickHouse 24.8.14.39 (Mac-стенд, 12 сценариев); тот же тест добавлен в CI-job `integration`.

PostgreSQL отвечает на тот же дрейф своими SQLSTATE — `42703 undefined_column` и
`42883 undefined_function` (`sum(text)`, `trunc(double precision, integer)`, `max(jsonb)`), —
и с S7b (verifier 131) они читаются так же: по SQLSTATE драйвера, не по тексту, 42703
объясняется удалённой колонкой, 42883 — колонкой с другим типом; `EXPLAIN` даёт план без
оценки, exact SELECT не отправляется, `max()` колонки времени события переспрашивается
одним `count(*)`, `42501 insufficient_privilege` exact SELECT'а — отказ. Дрейф
сопоставляется с кодом по виду, не по месту ошибки в запросе, поэтому evidence плана на
обоих движках говорит «taken to mean». Каталог PostgreSQL
показывает все колонки независимо от прав роли, так что скрытая колонка удалённой не
читается. Найдено живым тестом на PostgreSQL 16.15 (Mac, 12 сценариев), тест добавлен в
`integration` с `postgres:16`. Greenplum и Greengage идут тем же путём, но живьём не
прогонялись ([спека](specs/unanswered-engine.md)).

Отказ ClickHouse с S8 (verifier 132) тоже читается по коду, а не по тексту, как отказ
PostgreSQL — по SQLSTATE: `497`, `291`, `60`, `81` — отказ при любых словах вокруг, любой другой
код — не отказ. Текст ошибки цитирует имена из запроса, и прежде `47` по удалённой колонке
`access_denied_at` читался как отказ: решение «отказ это или дрейф» зависело от имени колонки.
Слова отказа читаются только у ошибки без кода и без SQLSTATE. Коды сняты живьём на
ClickHouse 24.8.14.39; `291` не встречен и оставлен, потому что прежний текст его ловил.

Отказ роли читать каталог колонок (`pg_attribute`, `system.columns`) с F1 (verifier 133,
ADR 0010) — «колонки неизвестны» (`columns=None`), а не пустой каталог. Прежде пустой ответ
означал, что удалены объявленные колонки, до которых роль не лишена доступа:
`physical.column_absent` (block) по витрине, которая их держит, и этот «дрейф» объяснял
`42703`/`47` плана и `max()`. Теперь `dwh.physical` такие колонки не сравнивает (до D2 собственного
review не давал — покрытие неполное, как у непрошенного вопроса; с D2 — `physical.not_observed`),
а `42703`/`47` без объяснения кончает прогон; отвеченный пустой каталог читается как прежде. Тот же дефект у вопроса о
наличии витрины PostgreSQL: отказ `pg_tables`/`pg_views` давал `access.table_absent` (block) по
читаемой витрине; теперь за отказом следует `to_regclass` имени. Материализованное
представление (relkind `m`) не входило ни в одно из двух — вопрос читает и `pg_matviews`. Правила проверок не менялись —
меняется факт пробы, поэтому bump verifier, а не check. Живьём — `REVOKE SELECT` на
`pg_attribute` и на `pg_tables`/`pg_views` на PostgreSQL 16.

Другое имя того же типа PostgreSQL с F2 (verifier 134, check 84, ADR 0010) — не смена типа: на ядре
PostgreSQL (`postgres`, `greenplum`, `greengage`) `column_drift` сравнивает обе стороны после
канонизации имён (`float8` — `double precision`, `int4` — `integer`, `varchar(n)` — `character
varying(n)`, `timestamp` — `timestamp without time zone`, `float(p)`, `numeric(p)`, `char` без
длины, `bpchar(n)`, массив любой размерности — одна пара скобок, как печатает `format_type`). Прежде такая пара была `physical.type_drift` (review) и объясняла `42883` плана и
`max()`, то есть ошибку самого запроса выдавала за дрейф витрины; теперь `42883` по колонке того же
типа кончает прогон. Написание вне правила (имя в кавычках или со схемой, `serial`) сравнивалось
как написано до D1. ClickHouse F2 не трогал: его `Int8` — 8-битное целое, а у PostgreSQL `int8` — `bigint`.
Меняется правило проверки — bump check; verifier вместе с ним, потому что identity прогона держит
только версию verifier. Таблица имён сверена живьём: колонка в каждом написании на PostgreSQL 16
читается через `format_type`, как её читает проба.

D1 (verifier 135, check 85, ADR 0012) доводит правило до имени, которое печатает движок, и на
ClickHouse: модуль `semantic/column_types.py` (до E6a — `verification/column_types.py`) читает объявленное написание в имя
`system.columns` (`BIGINT` — `Int64`, `INT(11) UNSIGNED` — `UInt32`, `DECIMAL(18,2)` —
`Decimal(18, 2)`, `Decimal64(4)` — `Decimal(18, 4)`, `TIMESTAMP(3)` — `DateTime64(3)`, обёртки
`Nullable`/`LowCardinality`/`Array`/`Map` насквозь) и в имя `format_type` на ядре PostgreSQL
(имя в кавычках или с `pg_catalog`, `serial`, `national`/`nchar`, `bit`, ключевое слово `ARRAY`,
нули перед числом, точность времени от шести цифр; `serial` — только на объявленной стороне:
`format_type` не печатает serial, и `serial4` каталога — свой тип, например домен). Разбор
ClickHouse — токены и рекурсивный спуск с пределом глубины, без регулярного выражения на весь
тип; у PostgreSQL — регулярные выражения, каждое из которых сопоставляет текст одним способом.
Чего правила не читают (`Tuple`, `Enum`, `TIME`, `DECIMAL()`), остаётся как написано — ошибка
в сторону review. Сравнивает ключ `compared_name`: имя движка без пробелов у скобок, запятых и
`=`; текст в кавычках — имя, а на ClickHouse и строка — посимвольно, пробел внутри имени —
содержимое, регистр не сворачивается (у PostgreSQL непрочитанное имя вне кавычек
сравнивается в нижнем регистре, как его сворачивает грамматика). До D1 сравнение убирало все пробелы и регистр и
внутри строк, и `Enum8('a' = 1)` сходился с `Enum8('A' = 1)` — другим типом. Таблица имён
сверена живьём на ClickHouse 24.8, PostgreSQL 16 и ядре 9.4.26. Тем же именем `sql.compile`
решает, точен ли член доли на PostgreSQL. С E6a (verifier 141, check 87, ADR 0013) тем же
именем читают тип и классы паритета dbt-формул, и член доли на ClickHouse — точен ли он и
nullable ли: `BIGINT`, `DECIMAL(18,2)`, `Nullable(BIGINT)` дают тот же reference SQL, что
`Int64`, `Decimal(18, 2)`, `Nullable(Int64)`; непрочитанное написание (`IntervalDay`,
`Decimal(100, 2)`), которое префиксный разбор раньше считал точным, — находка
`sql.ratio_inexact_term`. Модуль переехал в `semantic`: его читают и `semantic`, и
`verification`, а `semantic` из `verification` ничего не импортирует.

D2 (verifier 136, check 86, ADR 0012) закрывает ложные вердикты об отношениях и отказах из
бэклога F1. Внешняя таблица PostgreSQL (relkind `f`) не входит ни в `pg_tables`, ни в
`pg_views`, ни в `pg_matviews` — вопрос о наличии читает и `pg_class`; прежде такая витрина была
`access.table_absent` (block). Гранты `INSERT`/`UPDATE`/`DELETE`/`TRUNCATE` на materialized
view не считаются (колоночные тоже) — у текущей роли и у ролей за `SET ROLE`: движок отвечает
на любую такую запись в неё `42809` при любых грантах, а прежде такие гранты давали
`access.role_writable` (block). Меняет такое представление только `REFRESH`, поэтому
взвешиваются владение, как у любой витрины, и `MAINTAIN` — привилегия PostgreSQL 17, которую
несут и `GRANT ALL`, и членство в `pg_maintain`. Вопрос о ней выбирает ветку по
`server_version_num` внутри себя: 16 и ядро 9.4 слова не знают, ниже 17 ответ — false. Чистое
evidence называет эти представления. Matview без данных (`WITH NO DATA` при создании или
последнем `REFRESH`) отвечает на чтение `55000`, и прогон кончался exit 2; теперь за `55000` следует
вопрос `pg_matviews.ispopulated`, и `false` — витрина есть, но не читается (`populated=false`,
`access.table_unpopulated`, block). Другой ответ оставляет `55000` концом прогона: это состояние
бывает не только у matview. Читаемая витрина с отказанным каталогом колонок —
`physical.not_observed` (review), а не pass с неполным покрытием: роль, которой отказан только
вопрос о типах, больше не прячет смену типа за вердиктами других проверок; меняется правило
проверки — bump check. Отказ `system.tables`/`system.columns` на ClickHouse 24.8 не
воспроизводится: пользователь видит свои таблицы и при `REVOKE`, и при
`select_from_system_db_requires_grant`. Живой тест закрепляет `REVOKE` при конфигурации по
умолчанию; настройку сервера тест не переключает, она проверена один раз вручную. Границы —
сервер FDW, не ответивший на чтение (exit 2), гранты записи обёртки, которая не пишет
(`file_fdw`, ошибка в сторону block), и чужая сторона внешней таблицы — в бэклоге. Живьём —
PostgreSQL 16, ядро 9.4.26, PostgreSQL 17.12 (`MAINTAIN`) и ClickHouse 24.8.

F3 (ADR 0010) прогнал живой файл `tests/test_decision_live_postgres.py` целиком на временном
PostgreSQL 9.4.26 — ядре Greenplum 6 и Greengage 6: 17 из 17, те же SQLSTATE за те же дрейфы,
отказанные каталоги и таблица имён типов; код гейта не менялся. Это проверка ядра, а не
Greenplum: свои каталоги, MPP, распределение и планировщик Greenplum (GPORCA, `Motion` в
`EXPLAIN`, из которого читаются факты стоимости) ею не покрываются. Прогон разовый: CI
ядро 9.4 не запускает.

Если `_ident` коллектора не принимает временную колонку или компонент имени таблицы,
он поднимает `UnsafeIdentifierError(ValueError)` с прежним `repr` имени. CLI-проба
перехватывает только этот тип вокруг `collect` и возвращает usage error
`cannot build environment query: unsafe identifier: …`: exit 2, пустой stdout,
без evidence. Это локальный отказ построения SQL, отдельно от `EnvironmentProbeError`.
Соединение и запросы к каталогам к этому моменту могут уже состояться; порядок,
допустимые имена, grading и версии evidence сохранены. Отсутствие таблицы и ранний
отказ чтения PostgreSQL остаются фактами. Прямой `collect` сохраняет подкласс
`ValueError`; неожиданные `ValueError` и `RuntimeError` не перехватываются.

С T-80 `SQLGuardError` внутри того же вызова `collect` становится `VerifyError`:
`error: cannot execute environment query: SQLGuardError`, exit 2, пустой stdout,
без evidence. Текст исключения не печатается: parser diagnostics могут содержать SQL,
переносы и terminal controls. Отказ не становится `cost.not_measured` или verdict.
Перед `collect`, после catalog connection factory, CLI добавляет один `NullHandler`
логгеру `sqlglot`: его parser warnings тоже могут раскрыть SQL через `logging.lastResort`.
С E1 общий `verify` подавляет этот логгер на всём прогоне, включая пользовательские handlers,
и восстанавливает состояние по завершении. Прямые вызовы collector/runtime вне `verify`
сохраняют настройки логирования приложения.
Guard, прямые collector/runtime вызовы, порядок соединений и catalog queries,
успешные payload и версии 98/73 сохранены. Каталоги и создание runtime connection
могут предшествовать отказу; запрещённый runtime SQL не исполняется. Перехват не
покрывает catalog connection factory и посторонние исключения нашего кода; `TokenError`
непосредственно парсера с E1 становится `SQLGuardError`.
Проверка подставляет SQL через `PlanQuestion` и использует настоящий guard с fake DWH;
такой output обычного typed compiler не доказан.

Загрузка Settings для `decision verify --dwh` и `decision capture` имеет отдельную
CLI-границу: `ValidationError`, `OSError` и `UnicodeError` становятся `VerifyError`,
exit 2, пустой stdout, одна строка `error: cannot load settings: …`, до построения
DWH-фабрики, соединения и записи. Для валидации выводятся только до трёх известных
верхнеуровневых полей и коды ошибок, остальные ошибки сосчитаны; неизвестное место
обозначается `<settings>`. Значения, сообщения валидатора и context не выводятся.
Для I/O и Unicode выводится только класс. Перехват ограничен вызовом `get_settings()`;
offline verify, общий загрузчик настроек и v1-команды сохраняют поведение.

### 12.2 REST

`/api/v1` не меняется. `/api/v2` появляется после стабилизации Pydantic-моделей
и вызывает те же application use cases, что CLI. HTTP schema не становится
местом бизнес-логики.

### 12.3 MCP

Семантический слой стал входом AI-агентов через MCP (ADR 0012): агент, который меняет метрику,
доходил до гейта только через shell. D5 — `auto_bi decision mcp`, read-only MCP-сервер на stdio
поверх тех же use cases, что CLI (`auto_bi/mcp/`, [spec](specs/mcp-server.md)). Решения и почему:

- **Без SDK.** Сервер инструментов на stdio — один файл JSON-RPC (`server.py`); SDK `mcp` тянет
  web-стек в lock. Сервер dual-era: версия 2026-07-28 stateless — версия протокола и capabilities
  клиента в `_meta` каждого запроса, `server/discover`; старые клиенты — `initialize` (2025-11-25,
  2025-06-18) на процесс.
- **Инструмент = команда.** `validate`, `verify`, `evidence`, `runs` отвечают тем JSON, что их
  команда печатает с `--json` (список `runs` — под ключом `runs`, текст артефакта — под
  `payload`); `isError` — ровно там, где команда выходит с 2 (плюс artifact
  с чужим digest'ом). Вердикт `block` — ответ, не ошибка. Новый use case `impact` — шаг
  `impact.products` гейта без прогона: агент узнаёт, чьи числа задевает изменение, до запуска
  гейта; тест держит равенство с payload гейта.
- **Запись — одна и у оператора.** `verify` есть, только если сервер запущен с `--evidence`, и
  пишет bundle туда; ключи подписи и доверия — конфигурация сервера, не аргументы вызова. BI и
  движок не достижимы: `--dwh` в MCP нет.
- **stdout — только протокол.** Сервер держит дубликат stdout под сообщения и направляет stdout
  процесса в stderr: ни `print` библиотеки, ни запись в дескриптор 1, ни печать до старта,
  которую держит буфер `sys.stdout`, не ломают поток.

Сервер не песочница: пути читаются как в CLI, правами запустившего. Долгие операции (Tasks
extension), прогресс, отмена, `outputSchema` и HTTP-транспорт не реализованы — запросы
обслуживаются по одному, по порядку (бэклог).

### 12.4 Pull request (D3, ADR 0012)

Изменение семантики ревьюят в pull request, и инструменты этого класса (dbt CI, Datafold, Recce —
рыночный срез 2026-11-13) отвечают прямо там. Гейт отвечал exit code, строками stdout и bundle,
чей `reports/summary.md` написан для владельца. D3 добавляет два слоя и не меняет ни вердиктов, ни
версий evidence, ни байтов bundle: 11 прогонов пилотов дали те же digest'ы, что `9407f8c`, а тест
сравнивает отчёт и каждый файл bundle прогона с `--pr-comment` и без него.

`decision verify --pr-comment <file>` (`verification/pull_request.py`) пишет Markdown после того,
как bundle запечатан и перепроверен: вердикт и факты прогона, фразу `owner_action` из summary,
секции «что блокирует», «чьи числа», «что нужно человеку», advisory и «не сделано», свёрнутую
таблицу всех проверок и команду `decision evidence --expect-digest`. Источник — проверки прогона и
payload `impact.products`, прочитанный обратно из bundle с закреплённым digest'ом и ключом подписи;
своих находок комментарий не добавляет. Чтение обратно, а не память процесса, — чтобы комментарий
называл только то, что лежит в bundle: если payload не читается, пишется комментарий «no verdict»
и exit 2, а не устаревший зелёный. Комментарий — не evidence: в bundle он не входит, путь внутри
evidence-каталога — на любой глубине и в любом написании (ссылка, другой регистр там, где файловая
система его не различает) — отклоняется до прогона, запись атомарна.

Текст комментария — данные, а не ссылки GitHub: PR рендерит `@name` как уведомление, `#12`,
`GH-12` и ссылку на issue — как запись в timeline этого issue. Значение — code span, непечатаемые
символы напечатаны escape-последовательностями; слово детали с `@`, `#`, `://`, `gh-N` или `www.` —
code span, в остальных словах экранируется ASCII-пунктуация; HTML — только `<details>`. Размер —
60 000 единиц UTF-16 при лимите GitHub 65 536 символов: значения и списки обрезаются по капам,
дальше секции выпадают с конца, и комментарий их называет; голова и футер помещаются в 8 192
единицы при любых значениях.

Composite Action `action.yml` — интеграция с CI, а не DecisionOps `actions` (proposal-only, по-прежнему
выключены): BI он не трогает и пишет только комментарий в PR workflow'а, который его запустил,
токеном этого workflow. `auto_bi/github_action.py` (stdlib) запускает `decision verify` дочерним
процессом без токенов в окружении. Модуль и гейт запускаются изолированно (`python -I -X utf8`):
рабочий каталог — checkout PR — и `PYTHONPATH` не входят в `sys.path`, иначе `auto_bi/` или
`json.py` из PR исполнились бы вместо Action, с токеном в окружении. Раннер читает workflow-команды
из обоих потоков шага, а предупреждение sqlglot цитирует SQL чарта из PR вместе с переводами строк,
поэтому stderr гейта Action выводит после его выхода между `::stop-commands::<token>` и
`::<token>::`; токен случаен и выбран после выхода гейта. `pull_request_target` отклоняется: он
отдаёт write-токен и секреты базового репозитория job'у с файлами PR. Входы приходят как `DECISION_GATE_*` (не `AUTO_BI_*` — их читает
`Settings`) и в скрипт не подставляются: `${{ }}` внутри `run:` — script injection. Один комментарий
на продукт: маркер `sha256(product)[:16]` в первой строке и автор `comment-author`; чужой
комментарий или маркер не в первой строке не правится. Токен уходит только на `GITHUB_API_URL` по
https (http — только loopback), редиректы не следуются. Отказ GitHub (read-only токен форка) —
warning; exit шага задают вердикт и `fail-on`, а прогон без вердикта роняет шаг при любом
`fail-on`. Зависимости Action берёт из своего `uv.lock` (`uv run --no-env-file --frozen --no-dev --project
"$GITHUB_ACTION_PATH"`), так что репозиторию пользователя Python-проект не нужен. С E1 все
дочерние команды получают `AUTO_BI_NO_ENV_FILE=1`, а внешний uv получает `--no-env-file`:
файл `.env` checkout'а не читается и при `UV_ENV_FILE` из workflow или runner
(`tests/test_entry_settings.py`, `tests/test_action_metadata.py`).
`setup-uv` получает явную версию из `.uv-version` самого Action; тот же источник задаёт uv
для locked-проверки его `uv.lock` в CI. Тега,
релиза и Marketplace нет — workflow пинит commit. Контракт и границы —
[pull-request comment](specs/pull-request-comment.md).

### 12.5 Инвентарь Superset (D6, ADR 0012)

`decision verify --dashboards` читает по спеке на доставленный дашборд, и до D6 оператор писал
каждую руками: дашборд без спеки — `bi.spec_missing`, и гейт не отвечает ни за одну его плитку.
`auto_bi decision inventory` читает дашборды Superset 4.1.2 (только GET: дашборд, его чарты и
датасеты; кроме них — логин клиента: `POST /api/v1/security/login` и
`GET /api/v1/security/csrf_token/`, перед первым запросом и ещё раз после ответа 401) и пишет
спеки туда, где их ищет `verify` (`<out>/<сегменты>/<имя>@<версия>.yaml`), плюс `inventory.json` —
что записано, какой формы каждый прочитанный чарт и на какой базе Superset его датасет (чарт,
отказавший дашборду, — только в `refusals`), и почему не записано остальное
([spec](specs/superset-inventory.md)). Вердиктов инвентарь не добавляет и в BI не пишет: это read
model, и спека должна верно говорить лишь то, что гейт у неё спрашивает, — что читает и что
считает плитка.

- **Четыре формы чарта, по порядку.** *Типизированный* — точный `ChartSpec` IR: только такой чарт
  гейт может назвать `computes_metric`, поэтому в эту форму берётся лишь то, что IR говорит
  точно (замкнутый набор viz, физический датасет, простые агрегаты и измерения по колонкам,
  которые описывает ответ о датасете, фильтры с оператором IR на значениях, которые Superset
  сравнивает как написаны, ровно то зерно времени, по которому группирует Superset, без
  постобработки и без `stack: Expand`, все ключи `form_data` со значением известны, ни один
  нативный фильтр дашборда к чарту не применяется), и спека проходит `validate_spec` и
  компилятор контракта Superset на модели. *Отрисованный SQL* (E4b-1, читатель инвентаря 2) —
  чарт в области E4a: сохранён, его сохранённый контекст свеж и того viz, что рисует дашборд,
  viz из списка 4.1.2 с `chart/data`, ни Jinja (в чарте, в контексте, в полном определении
  датасета), ни нативного фильтра, ровно один запрос. Тогда плитка — `raw_sql` из SQL, который
  Superset отрисовал для аккаунта инвентаря (`GET chart/{id}/data?type=query`). Гейт разбирает
  чтения этого SQL, как у любой SQL-плитки: без `*` и неразрешённых чтений плитка прочитана
  целиком, а `*` (например, из виртуального датасета `SELECT *`) оставляет `chart.sql_partial`;
  `computes_metric` она не бывает. *Составной SQL* (E4b-2, читатель 3) — набор чтений
  `buildQuery` одного из 29 современных viz Superset 4.1.2 по белому списку ключей
  `form_data`: названные колонки, выражения метрик и вычисляемых колонок из полного
  определения датасета, фильтры, сортировка и колонка времени. Общий с E4b-1 кэш делает
  не больше одного `GET dataset/{id}` на датасет дашборда. Плитка не содержит внешней `*`,
  виртуальный SQL остаётся подзапросом; его `*` сохраняет частичное чтение. Jinja,
  нативный фильтр, annotation, неизвестный вход или непрошедший guard/контракт оставляют
  завышенное чтение с причиной `composite_sql:`. Составная плитка тоже не получает
  `computes_metric`; типизированная и отрисованная формы имеют прежний приоритет.
  *Читающий SQL* — всё остальное: таблица с `raw_sql`
  из `SELECT *`, всех SQL-фрагментов чарта и всех сохранённых метрик и вычисляемых колонок
  датасета. Это не тот SQL, что исполняет Superset, а завышение: он читает не меньше, и гейт
  называет плитку `chart.sql_partial`.
- **Ложный `computes_metric` хуже `sql_partial`.** Плитка, названная метрикой, которую она не
  считает, даёт гейту уверенность, которой нет; плитка «прочитана частично» честно говорит, что
  ответа нет. Поэтому типизация — исключение: на корпусе `load-examples` (11 дашбордов, 110
  чартов) типизированы 6, 103 читаются как SQL и 1 отказан (SQL датасета с голым `UNION` не
  разбирается в диалекте ClickHouse).
- **Плитка читается такой, какой её открывает дашборд.** Что зритель выбирает потом — значение
  нативного фильтра, кросс-фильтр, drill, стек из extra controls area-чарта, — не читается. Ключ,
  которого нет в сохранённом `form_data`, читается так, как его заполняет дашборд, — дефолтом
  контрола viz (`applyDefaultFormData`): `row_limit` у pie 100, у table 1000, у
  line/bar/area/heatmap/pivot 10000; у big number и у `row_limit`, сохранённого пустым, —
  `ROW_LIMIT` Superset, 50000. Нативный фильтр типизацию по-прежнему снимает: фильтр с дефолтом
  добавляет его в запрос уже при открытии, а есть ли дефолт, не читается.
- **Что меняет запрос, сверяется по исходникам Superset 4.1.2, а не по имени ключа.**
  `granularity_sqla` фабрика контекста запроса (`_apply_granularity`) ставит на место временной
  оси x и снимает все фильтры по колонке этой оси (или колонке временного диапазона), фильтруя её
  диапазоном времени чарта; нетемпоральную `get_sqla_query` заменяет главной колонкой времени
  датасета. Зерно времени Superset ставит на каждую временную колонку, которую шлёт осью
  (`BASE_AXIS`): ось x у line/bar/area/heatmap, первую колонку table, отмеченную
  `temporal_columns_lookup` (её он переносит вперёд), каждую строку и колонку pivot, отмеченную
  lookup или равную `granularity_sqla`, — и на любую другую колонку, равную `granularity_sqla`.
  IR огрубляет только первое измерение, поэтому чарт, огрублённый иначе, не типизируется. Начало
  периода Superset берёт от колонки, приведённой к `DateTime` (`toStartOfMonth(toDateTime(col))`,
  `ClickHouseBaseEngineSpec`), чей диапазон — 1970–2106, поэтому зерно типизируется только на
  колонке `Date`, `DateTime` или `DateTime('<зона>')` (и в `Nullable`/`LowCardinality`) — белый
  список: не на `Date32`, `DateTime64` или агрегатном состоянии такой колонки (диапазон шире) и
  не на колонке без названного типа; `P1D` — день IR только на колонке `Date`: у колонки времени
  Superset берёт начало суток. `Date` хранит дни с 1970-01-01 до 2149-06-06, а приведение даёт
  полночь дня в поясе сервера; `DateTime` держит её до 2106-02-07 06:28:15 UTC. Полночь позже
  ClickHouse 24.8 (проверено вживую на clickhouse-local 24.8.14.39) при умолчательном
  `date_time_overflow_behavior` заворачивает в 1970: день с 2106-02-08, а при поясе западнее UTC
  больше чем на 6 ч 28 мин (America/Los_Angeles) — с 2106-02-07, Superset относит к другому
  периоду, чем типизированная спека, на любом зерне. Полночь раньше 1970 ClickHouse при любом
  `date_time_overflow_behavior` переносит на полночь 1970-01-02: при поясе сервера восточнее UTC
  в 1970 (Europe/Moscow) 1970-01-01, `Date` по умолчанию в ClickHouse, попадает у `P1D` в другой
  день, а неделя, месяц, квартал и год у него те же. Ни значений, ни пояса сервера инвентарь не
  читает, поэтому это названная граница, а не проверка.
  Ответ `/dashboard/{id}/datasets` урезан до колонок, которые называют некоторые ключи
  `form_data` (`data_for_slices`), поэтому каждая читаемая колонка должна быть в ответе с
  булевым `is_dttm`. `filter_values_handler` приводит текст к типу числовой и bool-колонки,
  число на колонке времени читает как epoch-миллисекунды, на bool-колонке — как истину,
  обрезает у текста табы и переводы строк, а `<NULL>` и `<empty string>` читает как другие
  значения. Из двух метрик с одной меткой Superset считает первую (`extractQueryFields`), а
  pivot суммирует записи, сложенные в одну ячейку, — поэтому у pivot типизируются только
  `SUM` и `COUNT`.
- **Типизированная спека, которую отвергает `bi.contract`, не пишется.** Такая спека
  блокировала бы каждый прогон по причине, которую не вызывало ни одно изменение; чарт, не
  прошедший `validate_spec` или компилятор, уходит в читающий SQL.
- **Дашборд пишется целиком или не пишется.** Спека без плитки читалась бы как дашборд без неё.
  Отказ называет причину: больше 12 чартов (лимит `DashboardSpec`; снять его — изменение IR,
  решение владельца), нет чартов, датасет чарта не среди датасетов дашборда, с `--database ID`
  датасет чарта в другой базе Superset (модель называет таблицы одной базы), у датасета чарта нет
  схемы (у физического или виртуального), читающий SQL не проходит SQL-guard в диалекте
  ClickHouse, спека дашборда целиком не проходит `validate_spec` или компилятор (чарт ответил
  дважды). Отказ по SQL называет место сбоя, но не цитирует SQL: в SQL датасета бывает учётная
  запись. На части битого SQL sqlglot 30 падает не своей ошибкой (`AttributeError` на
  `"region" ('North')` — забытый `IN`, `ValueError`, `IndexError`), и сообщение такой ошибки тоже
  цитирует токен, поэтому отказ называет только её класс. По той же причине причина
  нетипизированного чарта называет сохранённую метрику именем, а ключ `form_data`, не являющийся
  именем, — в кавычках, с escape-последовательностями. Из SQL метрики в причину может попасть
  только колонка, которую агрегирует `AGG(column)`: её называет проверка модели, когда в модели
  такой колонки нет; литерал или иная часть SQL — никогда. Гейт тогда говорит
  `bi.spec_missing`. Выход: 0 — всё записано, 3 — отказан хотя бы один, 2 — инвентарь не снят
  (в том числе id или slug, который не текст UTF-8, и текст ответа с одиночным суррогатом,
  который escape `\uD800` в JSON доносит до `inventory.json`, где его не записать: тогда не
  пишется ничего).
- **Выход — новый каталог.** Файлы пишутся в staging рядом (права как у `mkdir` под umask) и
  переименовываются в конце. Сбой ответа Superset не оставляет ничего; сбой записи или
  прерывание — ни вывода, ни staging (каталоги, созданные над выводом, остаются). Спека читается
  обратно той же: SQL — блоком, где YAML это позволяет, текст с U+0085 — в двойных кавычках
  (в блок или в одинарные кавычки PyYAML пишет этот символ как есть, а читает обратно другим).

Проверено на стенде Mac (2026-11-14; Superset 4.1.2 + ClickHouse 24.8, дашборд из 6 чартов над
`dm.sales_daily`): 3 типизированных чарта — `computes_metric` для `metric://sales/revenue`, 3
читающих SQL — `chart.sql_partial`, `bi.contract` проходит. Отложено (бэклог D6b): точный составной
читающий SQL по viz, отрисованный SQL и `query_context`, нативные фильтры дашборда в IR,
row-level security, лимит 12 чартов, датасет без схемы, `COUNT(*)`.

## 13. Observability

Существующие `trace_events` и `llm_calls` сохраняются для v1. DecisionOps event
имеет `run_id`, `product_id`, `check_id`, `semantic_digest`, `policy_digest`,
`status`, `duration` и correlation id.

- Span names и основные attributes — low-cardinality.
- SQL/result/prompt bodies не записываются в spans по умолчанию.
- Audit trail отделён от operational trace и имеет собственную retention.
- Evidence bundle содержит ссылки на traces, но его корректность не зависит от
  доступности telemetry backend.
- Telemetry failure не меняет gate verdict, но фиксируется advisory check, если
  policy требует наблюдаемость.

## 14. Использование текущего кода

| Текущий модуль | Роль в новом проекте | Ограничение |
|---|---|---|
| `ir/spec.py` | presentation/query IR | не расширять lifecycle полями |
| `ir/validate.py` | semantic validation | вызывается до любого SQL/BI seam |
| `semantic/model.py` | native source schema | не выдавать за полный MetricContract |
| `semantic/dbt_import.py` | enrichment baseline | не выдавать за MetricFlow gateway |
| `agent/sqlgen.py` | deterministic query compiler | SQL digest после final render |
| `agent/sql_guard.py` | execution security gate | exact SQL, actor-bound role |
| `agent/query_plan.py` | run-local plan/trial evidence | не reuse между snapshots/runs |
| `advisor/*` | physical/cost checks | finding превращается в CheckResult |
| `adapters/*` | delivery + source pure builders | remote build запрещён release gate |
| `agent/insights.py` | будущие skill primitives | thresholds требуют calibration |
| `store/db.py` | v1/local operational patterns | не наращивать до нового god store |
| `eval/*` | VQR/scenario harness seed | expected results отделены от prompts |
| `api/*` | v1 compatibility | v2 добавляется рядом |

## 15. Verification strategy

### 15.1 Contract layer

- strict unknown-field rejection;
- round-trip без потерь;
- deterministic JCS digest на official vectors;
- stable ids и version invalidation;
- claim/evidence referential integrity;
- path confinement и redaction.

### 15.2 Semantic и result layer

- seeded formula, grain, time, additivity, policy и removal diffs;
- loss-aware native/dbt/Ossie fixtures;
- row-order-independent reconciliation;
- exact decimal и bounded float tolerance;
- null/zero/missing distinctions;
- metamorphic aggregate properties;
- provenance кандидатного числа: по одному неверному полю attestation за раз, и ни одна
  находка не блокирует.

### 15.3 Release scenarios

| Сценарий | Покрыт |
|---|---|
| breaking metric change блокируется с exact impact | ✅ `tests/test_decision_verify.py` — 4 seed'а (formula, grain, event time, removed field) до владельца, дашборда и плитки |
| impact доходит до чарта, а нечитаемая плитка названа | ✅ `tests/test_decision_chart_impact.py` + gate-прогон в `tests/test_decision_verify.py` |
| presentation-only change не блокируется | ✅ там же |
| Superset/DataLens compile contracts используют общий canonical query | ✅ `tests/test_bi_contract.py` — сравнение **объектов** builder'ов, не результатов |
| отсутствие evidence ref ломает bundle validation | ✅ `tests/test_evidence_bundle.py` |
| gate не вызывает remote mutation methods | ✅ socket-запрет + mutation-spy на каждом глаголе обоих BI-клиентов |
| governed query дороже policy получает review | ✅ `dwh.cost` при `--dwh` (`tests/test_environment_checks.py`, `tests/test_environment_probe.py`, `tests/test_runtime_probe.py`): `max_scanned_rows` берётся только из плана; ClickHouse exact SELECT проверяет bytes+timeout с `FORMAT Null`, PostgreSQL потоково проверяет timeout; превышение и missing runtime evidence → review, успешная engine-enforced проверка → `cost.within_budget`. PostgreSQL scanned bytes остаются явно неизмеренными. Не «block»: число остаётся верным, а выпускать ли метрику дороже объявления — решение владельца |
| row/column restriction проверяется negative-тестом, а не декларацией | ✅ `dwh.security` при `--dwh` (`tests/test_environment_checks.py`, `tests/test_environment_probe.py`); прогнано вживую на ClickHouse 24.8.14.39 и PostgreSQL 14.24 — withheld column → block, применённая политика → review, RLS без permissive → block |
| stale source возвращает honest insufficient/block | ✅ stale **verified asset** → `asset.stale_snapshot` (review), недоступный результат → `insufficient`, freshness самого источника → `dwh.freshness` (review) при `--dwh` (`tests/test_environment_checks.py`) |
| поданное число нельзя выдать за проверенное | ✅ `results.provenance` (`tests/test_result_provenance.py` + gate-прогоны в `tests/test_decision_verify.py`) — число без attestation, из чужого snapshot'а, с чужой среды или из не-reviewed запроса названо, но не заблокировано. Ed25519 trust root аутентифицирует итоговый evidence producer, но факт исполнения runner'ом потребует изоляции private key внутри capture boundary |
| signed evidence нельзя прочитать как trusted с чужим ключом | ✅ `tests/test_evidence_signing.py` — self-verification writer'а, pinned public trust root, overlap-ротация, tamper/wrong-key/invalid-base64url negative paths и fail-closed artifact read |

### 15.4 Compatibility gate

После каждого behavioral slice запускаются focused tests нового namespace и
релевантные v1 regression tests. Полный существующий suite остаётся release
gate; live DWH/BI/LLM проверки не повторяются без изменённого seam или явной
acceptance необходимости.

## 16. Последовательность поставки

```text
Architecture bootstrap
  -> contract kernel + validate CLI
  -> native semantic snapshot + diff
  -> VQR + result comparator
  -> one-shot release/evidence gate
  -> pure Superset/DataLens compile conformance
  -> typed offline investigation + exploratory brief
  -> Astra xhigh modelled development review (ADR 0006)
  -> production-certified brief / recurring runs / PostgreSQL
  -> read-only MCP / proposal actions
```

Реальный technical pilot change и успешный synthetic task probe разрешили только
внутренний offline-срез typed investigation: strict plan, canonical supplied results,
deterministic skills, synthetic truth sets и evidence-backed Markdown без фонового
исполнения или удалённых мутаций. Этот срез реализован командой
`auto_bi decision investigate`; synthetic probe и `exploratory` brief не считаются
human outcome.

По решению владельца от 2026-09-12 следующий development gate — только моделирование
через Astra xhigh; человеческое review для продолжения разработки не требуется.
Конкретные срезы scheduler/PostgreSQL, notifications, REST/MCP или actions выбираются
после этого review, с собственными техническими gates. Synthetic review не измеряет
human time, не является human/design-partner evidence и не доказывает production
acceptance. Актуальный порядок —
[ADR 0006](adr/0006-modelled-review-development-gate.md); evidence-ограничения
[ADR 0004](adr/0004-synthetic-proxy-offline-investigation.md) сохраняются. Human
owner/design-partner outcome не измеряется и не входит в цели проекта
([ADR 0007](adr/0007-human-outcome-out-of-scope.md)).

## 17. Риски и решения

| Риск | Архитектурный ответ |
|---|---|
| Scope explosion | один vertical wedge; later modules gated evidence |
| Fork расходится с v1 | upstream baseline зафиксирован; v1 tests не удаляются |
| Canonical graph становится новым стандартом | private bounded model + adapters |
| Apache Ossie меняется | pin commit/tag + conformance corpus + explicit gaps |
| BI compiler расходится с build | shared pure builders + mutation-spy tests |
| Result comparator даёт false equivalence | typed schema/key/unit/completeness before values |
| Evidence слишком тяжёлый/чувствительный | content-addressed blobs + restricted store |
| Evidence signer скомпрометирован | внешний private-key path на Mac + `0600`; key identity в run id; overlap-ротация trust root |
| SQLite переписывается раньше продукта | file-based MVP + repository ports first |
| LLM создаёт ложную уверенность | deterministic verdict + typed claim classes |

## 18. Открытые продуктовые решения

Эти вопросы не блокируют contract kernel, но требуют owner evidence до
соответствующей фазы:

1. Первый pilot workflow и named owner.
2. Нужен ли отдельный distribution/package name до `v0.6.0`.
3. Где будет новый remote repository.
4. Нужен ли PostgreSQL в pilot или filesystem/SQLite достаточно.
5. Какой BI contract требует live result reconciliation первым.
6. Какой managed key custody/KMS заменит Mac file key перед production-контуром.

Подпись evidence и bootstrap trust root выбраны в
[ADR 0005](adr/0005-ed25519-evidence-trust-root.md); этот вопрос больше не открыт. Первый
внешний semantic source выбран в [ADR 0008](adr/0008-dbt-semantic-manifest-external-formulas.md).
Пункты 2 и 3 закрыты [ADR 0009](adr/0009-local-package-identity-no-publication.md): fork не
публикуется и не имеет remote, дистрибутив остаётся `autobi-agent` локальной версии — `0.6.0` с F6
[ADR 0010](adr/0010-finish-line.md). Пункт 3 пересмотрен [ADR 0011](adr/0011-public-repository.md): код форка —
в `main` публичного репозитория baseline, пакет в индексы не публикуется.

## 19. Bootstrap acceptance

Архитектурный bootstrap завершён, когда:

- отдельный repo существует и не имеет случайного remote;
- исходный `Auto_BI` и его untracked artifacts не изменены;
- стратегический input сохранён с проверенным hash;
- этот документ и ADR задают границы, состояния, data flow, security,
  persistence и verification;
- runtime остаётся byte-equivalent tracked baseline, кроме documentation;
- import smoke и offline focused verification baseline зелёные.

## 20. Источники

Локальные:

- [DecisionOps strategy snapshot](history/DECISIONOPS_STRATEGY_2026-08-21.md)
- [Auto_BI baseline architecture](ARCHITECTURE.md)
- [Current baseline state](CURRENT_STATE.md)
- [BIAdapter ADR](adr/0001-bi-adapter-contract.md)
- [Durable build-attempt ADR](adr/0002-durable-build-attempt-reconciliation.md)
- [DecisionOps additive control plane ADR](adr/0003-decisionops-additive-control-plane.md)
- [Synthetic proxy boundary ADR](adr/0004-synthetic-proxy-offline-investigation.md)
- [Ed25519 evidence trust-root ADR](adr/0005-ed25519-evidence-trust-root.md)

Первичные внешние:

- [Apache Ossie (formerly Open Semantic Interchange)](https://github.com/apache/ossie)
- [OpenLineage column-level lineage facet](https://openlineage.io/docs/spec/facets/dataset-facets/column_lineage_facet/)
- [RFC 8785 — JSON Canonicalization Scheme](https://www.ietf.org/rfc/rfc8785.pdf)
- [OpenTelemetry GenAI semantic attributes](https://opentelemetry.io/docs/specs/semconv/registry/attributes/gen-ai/)
- [MCP specification update 2026-07-28](https://blog.modelcontextprotocol.io/posts/2026-07-28/)
- [MCP Tasks extension](https://tasks.extensions.modelcontextprotocol.io/specification/draft/tasks)

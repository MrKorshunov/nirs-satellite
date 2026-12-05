# Реестр моделей, библиотек и исходных данных

Действующая тема и научный аналог зафиксированы в [программе НИР](research/RESEARCH_PROGRAM.md). Ссылки на модели времени перенаведения характеризуют предшествующий литературный обзор. [Исходные экземпляры Rocha и Git blob](../experiments/rocha_stage01/data/source.json) · [Манифест Swarm](../experiments/esa_orbit_validation/results/research_20261129/run_manifest.json)

## Публикации по планированию работы КА — 30.11.2026

[Реестр 18 первичных работ с DOI, URL, годом, типом доступного текста и ролью в исследовании](research/literature_register.csv). Разбор постановок и ограничений приведён в [научно-техническом обзоре](research/SCHEDULING_LITERATURE_REVIEW.md); полная версия включает [PDF](research/Mission05_StageIV_Literature_Review.pdf). Опорная статья: Rocha et al., *The integrated agile Earth observation satellite scheduling problem*, Computers & Operations Research (2025), DOI [10.1016/j.cor.2025.107212](https://doi.org/10.1016/j.cor.2025.107212). Аналоги для временно зависимого перенаведения: Barrault et al., CP 2026, DOI [10.4230/LIPIcs.CP.2026.3](https://doi.org/10.4230/LIPIcs.CP.2026.3); Stephenson and Schaub, JSR 2025, DOI [10.2514/1.A36097](https://doi.org/10.2514/1.A36097). Выводы этих статей не переносятся автоматически на собственные сценарии Mission 05.

## Источники и параметры интеграции Mission 05 — 29.11.2026

| Область | Источник и роль |
| --- | --- |
| Земное гравитационное поле | GGM05G, усечённое до степени/порядка 50×50; конвертация и проверенная реализация из experiments/esa_orbit_validation/. |
| Ориентация Земли | Локальная таблица IERS experiments/esa_orbit_validation/data/eop/finals2000A.all; временная привязка UTC/UT1/TT. |
| Атмосферное сопротивление | NRLMSISE-00 из Basilisk. Для расчёта с эпохой 2018 использован NASA OMNI; режим и хеши записаны в локальном convergence_summary.json. |
| Солнце и Луна | Эфемериды SPICE из experiments/esa_orbit_validation/data/spice (DE430); состояние Солнца подключено также к SRP и питанию. |
| Солнечное давление | Cannonball SRP. Один и тот же выход затенения Basilisk используется SRP и солнечной панелью. |
| Параметры КА | Масса Mission 05 10 кг, диагональные моменты инерции 0,12/0,16/0,20 кг·м². Не заменены параметрами Swarm. |

Для Mission 05 с эпохой 2026 выбран режим погоды constant: Ap=4 и F10.7=100 sfu. Это TEMPORARY_ENGINEERING_ASSUMPTION, а не историческое измерение. Эффективные площади сопротивления и SRP 0,2 м², Cd=2,2 и Cr=1,3 также временные допущения с постоянной эффективной площадью относительно ориентации. Финальный научно обоснованный набор данных относится к этапу V.

Внешние материалы: [каталог орбитальных продуктов ESA Swarm](https://swarm-disc.github.io/product-catalogue-tools/SW_SP3xCOM_2_.html), [DOI набора ESA](https://doi.org/10.57780/esa-8579355), [NASA OMNI](https://spdf.gsfc.nasa.gov/pub/data/omni/), [NAIF SPICE](https://naif.jpl.nasa.gov/naif/data.html).

Актуализация: 05.11.2026. Указана **область применения и план проверки**, а не автоматическое подтверждение физической достоверности всех моделей.

| Часть будущей программы | Предлагаемый открытый источник | Что используем | Ограничение и независимая проверка |
|---|---|---|---|
| Орбита, ориентация, съёмка, бортовая память, передача | [Basilisk](https://avslab.github.io/basilisk/) / [scenarioGroundLocationImaging](https://avslab.github.io/basilisk/_modules/scenarioGroundLocationImaging.html), [код](https://github.com/AVSLab/basilisk), ISC | Модули `spacecraft`, `groundLocation`, `locationPointing`, `simpleInstrument`, `partitionedStorageUnit`, `spaceToGroundTransmitter` | Пример — **модель абстрактных данных**, а не сертифицированная гиперспектральная камера или готовый радиолинк; проверить единицы, шаг времени, ограничения и баланс |
| Геометрическое покрытие и исследование конфигураций группировок | [TAT-C](https://tatc.readthedocs.io/), [код](https://github.com/code-lab-org/tatc), BSD-3-Clause | Оценка возможностей наблюдения и конфигураций при проектировании | Сам по себе не решает нашу задачу доставки данных/выбора операций; сопоставить окна с независимой моделью |
| Независимый контроль орбит и координат | [SatKit](https://satkit.dev/) или [Skyfield](https://rhodesmill.org/skyfield/earth-satellites.html) | Трансформации систем координат, SGP4 (для **существующих TLE**), контроль окон | Не использовать TLE вымышленного проектируемого КА как физически подтверждённую орбиту; контролировать эпохи, шкалы времени и системы координат |
| Точное расписание малых дискретных задач | [Google OR-Tools CP-SAT](https://developers.google.com/optimization/cp/cp_solver), [код](https://github.com/google/or-tools), Apache-2.0 | Интервальные/целочисленные ограничения, `NoOverlap`, оптимизация | Только дискретная модель; указать шаг сетки и статус `OPTIMAL`/`FEASIBLE`; независимо сверить полным перебором на малых задачах |
| Гиперспектральные данные | [Simera Sense HyperScape100](https://simera-sense.com/products/hyperscape100/) и точная редакция паспорта | Разрешение, число каналов, битность, режимы и ёмкость | Не смешивать поколения документации: **есть паспорта с различной разрядностью и диапазонами**; фиксировать версию перед расчётом |
| Облачность — поздний этап | [ERA5](https://cds.climate.copernicus.eu/datasets/reanalysis-era5-single-levels?tab=overview), Sentinel-2 L2A SCL | Временные погодные сценарии, маска пригодной площади | ERA5 — реанализ, не оперативный прогноз; SCL — классификация пикселей в моменты съёмки, не непрерывное наблюдение погоды |
| Исходный учебный репозиторий | [GitVerse python_for_bmstu_students](https://gitverse.ru/zayn/python_for_bmstu_students) | Сравнение структуры и функций; возможно математические идеи | Права на перенос кода не установлены; **пока не копировать** и не считать протестированным |

## Научные постановки, которые нужно сопоставить
- Rocha et al., 2025 — [совместное планирование съёмки и передачи](https://www.cirrelt.ca/documentstravail/cirrelt-2024-28.pdf), математические ограничения и benchmark.
- Zhu et al., 2026 — DOI 10.1016/j.ast.2025.111571, планирование с учётом доставки в срок.
- Valicka et al., 2019 — DOI 10.1016/j.ejor.2018.11.043, стохастические расписания при облачности.
- Paek et al., 2018 — DOI 10.1016/j.asr.2018.07.012, выбор орбитальной группировки по требованиям.
- Дарнопых и соавторы, 2013–2014 — проектирование группировки на основе планирования целевой работы (см. `RESEARCH_CONTEXT.md`).

**Что наше:** смысл целевого задания, правило зачёта **после доставки**, алгоритмы сравнения, проверка влияния планирования на необходимое число КА, экспериментальный протокол. Новизна не гарантируется и проверяется сравнением с близкими работами.

## Совместимость Windows
- У пользователя установлен Python 3.15 x64; текущая v0.1 работает в нём.
- **Отдельное исследовательское окружение: Python 3.13 x64** — рабочий выбор для Basilisk, TAT-C и OR-Tools.
- Basilisk 2.12.2 на PyPI требует `Python <3.15` и имеет wheel для Windows x64.
- TAT-C 3.6 документация указывает Python 3.10–3.14.
- OR-Tools 9.15 имеет wheel для Windows/Python 3.13.
- Пакеты **пока не установлены и не испытаны на пользовательском компьютере**. Версии зафиксировать при первом успешном запуске.

## Реестр параметров сценария (будущая схема)
Для каждого численного значения фиксировать:
`parameter_id | value | unit | source_url_or_document | source_revision | origin_type [datasheet/calculated/synthetic/observed] | uncertainty | checked_on`.

Начальный `scenarios/demo.json` полностью синтетический. Ни одно его значение не является валидацией реального КА.

## Орбитальный скрининг по ESA Swarm (29.11.2026)

| Тема | Первичный источник | Применение и ограничение |
|---|---|---|
| Swarm precise orbit COM/VAL | [ESA SP3xCOM_2_ catalogue and DOI 10.57780/esa-8579355](https://swarm-disc.github.io/product-catalogue-tools/SW_SP3xCOM_2_.html); [Swarm DISS](https://swarm-diss.eo.esa.int/#swarm/Level2daily/Latest_baselines/POD/RD) | Официальные ITRF/GPST COM эфемериды и VAL metadata; SP3 solution is a reference product, not truth. Raw archives are retained locally under the accepted access terms. |
| Земная ориентация | [IERS finals2000A.all](https://datacenter.iers.org/products/eop/rapid/standard/) | UT1−UTC and pole motion used in the frame transformation. The exact local file hash is recorded per run. |
| Поле тяжести | [CSR GGM05G ICGEM archive](https://download.csr.utexas.edu/pub/grace/GGM05/), [CSR notes](https://download.csr.utexas.edu/pub/grace/GGM05/GGM05_Notes.pdf) | Fully normalized zero-tide coefficients, degrees 10/20/50/100. CSR notes describe GGM05G as a GRACE/GOCE satellite combination and caution against truncation beyond about degree 210 without smoothing. |
| Solar/geomagnetic activity for drag | [NASA OMNI data description](https://omniweb.gsfc.nasa.gov/omniweb/html/ow_data.html), [OMNI2 hourly archive](https://cdaweb.gsfc.nasa.gov/pub/data/omni/low_res_omni/extended/) | Historical 3-hour ap and F10.7 files downloaded locally; source/year hashes and derived 23-input MSIS records are in the run manifest. Swarm mass/area/Cd are proxy assumptions, not Mission 05 parameters. |
| Sun/Moon ephemeris | [NAIF generic SPK kernels](https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/planets/) | Local DE430, leap-second and planetary constants kernels. Basilisk SpiceInterface states were checked against direct CSPICE queries with the same kernels; this is interface consistency, not independent orbit validation. |
| Drag and atmospheric scheduling | [Basilisk dragDynamicEffector documentation](https://avslab.github.io/basilisk/develop/Documentation/simulation/dynamics/dragEffector/dragDynamicEffector.html) | Atmosphere density, wind and dynamic-effector UpdateState are explicitly scheduled; force and density diagnostics verify nonzero loads. |

### Planning horizon evidence

The literature uses different horizons for different operations; it does not
establish one universal 24-hour requirement. Wang et al. describe a typical
one-day scheduling horizon in a particular constellation problem
([paper](https://www.sciencedirect.com/science/article/pii/S0360835211000702)).
Qiu et al. formulate dynamic Earth-observation planning with rolling horizons
([DOI 10.1155/2013/304047](https://doi.org/10.1155/2013/304047)). The CP 2025
agile scheduling paper describes a few-hour rolling horizon
([paper](https://drops.dagstuhl.de/entities/document/10.4230/LIPIcs.CP.2025.3)).
Accordingly, this project tests 24 hours as a day-ahead planning case, while
retaining shorter replanning intervals as a separate algorithmic decision.

## Отбор библиотек
1. Подтвердить лицензию и совместимость окружения.
2. Запустить официальный пример без изменения физической модели.
3. Зафиксировать конфигурацию, версии зависимостей и журналы.
4. Сверить минимум один расчёт с независимым эталоном.
5. Подключать через адаптер, без копирования исходников и без скрытой подмены физических допущений.

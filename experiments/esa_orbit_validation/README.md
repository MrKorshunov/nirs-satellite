# Частичная орбитальная валидация Mission 05 по ESA Swarm

Самостоятельный воспроизводимый эксперимент для частичной проверки
баллистической составляющей модели Mission 05 в Basilisk. Контрольные входы и
физическая конфигурация Mission 05 не изменяются.

## Данные и выбранные интервалы

После подтверждения пользователем действующих условий ESA загружены официальные
архивы SP3xCOM_2_ и соответствующие отчёты SP3xVAL_2_ для Swarm-A/B/C на трёх
независимых датах: 2014-01-11, 2016-01-11 и 2018-01-11 (GPST). Все девять
отчётов имеют `Product_Err=0` и `Quality_Indicator=000`; страницы 2 и 6
проверены визуально, резких разрывов графиков не выявлено. В каждом COM-файле
8640 состояний с шагом 10 секунд без пропусков и невалидных записей.

Ограничение проверки качества: отчёты не дают однозначного флага отсутствия
манёвра. Поэтому записи в [`data/selection.json`](data/selection.json)
документируют качество продуктов и визуальный просмотр, но не утверждают, что
манёвр исключён с абсолютной уверенностью. Эпохи выбраны и зафиксированы до
оценки остаточных ошибок модели.

Официальная документация каталога описывает SP3xCOM_2_ как SP3c. Фактические
архивы имеют заголовок `#dV`; парсер принимает заголовки SP3c/SP3d и считывает
числа из фиксированных 14-символьных полей, включая слитные положительные и
отрицательные компоненты скорости.

Сырые ZIP-файлы ESA и снимок IERS `finals2000A.all` хранятся локально в `data/`
и не коммитятся. Их имена и SHA-256 включаются в `run_manifest.json`, поэтому
повторный прогон можно сверить с исходными байтами.

## Система отсчёта и модели

Каталог ESA задаёт ITRF, GPS, шаг 10 с, положения в км и скорости в дм/с. Код
преобразует единицы в SI и преобразует GPST в абсолютное время через
`GPST = TAI - 19 s`; Astropy учитывает високосные секунды при выводе UTC.
Состояния ITRF преобразуются с их дифференциалами в `PrecessedGeocentric` на
среднем экваторе/равноденствии J2000, используя UT1−UTC и полярное движение из
фиксированного локального IERS `finals2000A.all`. SHA-256 таблицы и значения EOP
на эпохах сохраняются в манифесте.

Сравниваются два поля с одним и тем же GM и одинаковым начальным состоянием:

1. точечная масса Земли в Basilisk;
2. зональное поле GGM03S J2-only, степень/порядок 2.

Направление оси J2 преобразуется из ITRS в J2000 на старте и фиксируется на
один прогнозный виток. Каждый из девяти интервалов рассчитывается с шагом 10 и
5 с. Сохраняются остатки положения и скорости через 60, 300, 600, 1800 с и за
один осцулирующий виток, проекции RTN, трассы подспутниковых точек и непрерывные
окна, где геодезическое расхождение трасс не превышает 100 м, 1 км, 10 км или
100 км.

Заранее зарегистрированные пороги находятся в [`protocol.json`](protocol.json).
Это инженерные screening-критерии, а не заявленная точность ESA и не
требования миссии. Атмосферное сопротивление, давление солнечного излучения,
третьи тела и манёвры не моделируются; эксперимент не является полной
валидацией Mission 05.

## Запуск в Windows

1. Если проектное виртуальное окружение ещё не подготовлено, выполните
   `SETUP_NIRS.cmd`.
2. Запустите `RUN_ESA_ORBIT_VALIDATION.cmd` из корня репозитория.
3. Выходы будут в новом каталоге `experiments/esa_orbit_validation/results/`.

Эквивалентная команда из PowerShell:

```powershell
.\.venv\Scripts\python.exe -m experiments.esa_orbit_validation.run
```

Для ручного выбора входных файлов и места вывода доступны параметры
`--selection`, `--output` и `--eop`. При отсутствии локальной EOP-таблицы скрипт
скачивает её только с официального HTTPS-узла IERS. ESA-продукты автоматически
не загружаются: положите их в `data/raw/` и обновляйте выборку только после
проверки отчётов и непрерывности SP3.

## Выходные артефакты

- `metrics.csv` — ошибки для каждого аппарата, эпохи, модели, шага и горизонта;
- `aggregate.json` — RMSE, 95-й процентиль абсолютной ошибки, максимум и RTN;
- `step_sensitivity.csv` и `validation_summary.json` — сходимость шага и
  оценка заранее заданных screening-критериев;
- `trajectory.csv` — траектории Basilisk в J2000;
- `subtrack.csv` и `subtrack_windows.csv` — геодезические трассы и окна
  согласия с эталонной SP3-трассой;
- `swarm_[a|b|c]_errors.png` — графики ошибок по горизонтам;
- `run_manifest.json` и `status.json` — входные источники и хеши, версии ПО,
  координатная/временная привязка и статус результата.

## Источники

- [ESA Swarm SP3xCOM_2_ catalogue](https://swarm-disc.github.io/product-catalogue-tools/SW_SP3xCOM_2_.html)
- [ESA dataset DOI 10.57780/esa-8579355](https://doi.org/10.57780/esa-8579355)
- [ESA Swarm Data Dissemination System](https://swarm-diss.eo.esa.int/#swarm/Level2daily/Latest_baselines/POD/RD)
- [IERS finals2000A.all directory](https://datacenter.iers.org/products/eop/rapid/standard/)
- [IERS Bulletin A data endpoint](https://datacenter.iers.org/data/9/finals2000A.all)
- [Astropy GPS time format](https://docs.astropy.org/en/stable/api/astropy.time.TimeGPS.html)
- [Astropy ITRS](https://docs.astropy.org/en/stable/api/astropy.coordinates.ITRS.html), [PrecessedGeocentric](https://docs.astropy.org/en/stable/api/astropy.coordinates.PrecessedGeocentric.html), [Earth orientation table](https://docs.astropy.org/en/stable/api/astropy.utils.iers.earth_orientation_table.html)
- [Basilisk J2-only orbit example](https://avslab.github.io/basilisk/examples/scenarioBasicOrbit.html)

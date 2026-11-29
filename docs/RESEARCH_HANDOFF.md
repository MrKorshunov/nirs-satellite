# Передача этапа III НИРС

Обновлено: 29.11.2026. Это контрольная точка интеграции баллистики Mission05.

## Выполнено

- Конфигурация F интегрирована непосредственно в Mission05 и установлена основной в inputs/physical/orbit.json.
- legacy_point_mass и j2 сохранены; acceptance закреплён на legacy.
- UTC/EOP, ориентация Земли и геометрия миссии согласованы; общий eclipse output подключён к SRP и солнечной панели.
- Проведена сходимость F за 6 ч, mixed Mission05 на одном витке, 6 и 24 ч, сняты wall-clock, память и размеры выходов.
- Подготовлены команды запуска, отчёт, дорожная карта и инструкция следующему чату.

## Ветка и GitHub

- Репозиторий: MrKorshunov/nirs-satellite.
- Локальная ветка: feature/mission05-final-ballistics.
- База: research/esa-orbit-validation, SHA 96948ba8bc58a6a159a15d8d80623efc0f63a66c.
- main при начале работы: 65ea011cd9a74db5d83b3c342cc809fe138a07f2.
- PR №32 остаётся открытым draft и не изменён. PR №33 создан draft: https://github.com/MrKorshunov/nirs-satellite/pull/33; base — research/esa-orbit-validation. PR №33 построен поверх PR №32.
- Проверенный кодовый head PR №33: 8bb321da04165b2ebc60244f4f2a13f7295eeeac. GitHub Actions для него прошли: Python checks №216, Mission03 №80, Mission04 №56, Mission05 scientific readiness №41. После проверки добавлено только это обновление handoff.
- Первые Actions выявили неверный профиль в старых Mission03/04 CI-командах и отсутствие NumPy/Basilisk в dependency-free job; исправления внесены, повторные workflows прошли успешно.
- Слияние и тег mission05-physics-v1.0 не выполнялись.

## Физические решения

F: GGM05G-50×50, IERS EOP, NRLMSISE-00 drag, DE430 Sun/Moon gravity, cannonball SRP и eclipse. Масса Mission05 10 кг; диагональная инерция 0,12/0,16/0,20 кг·м². Временные параметры: эффективные drag/SRP area 0,2 м², Cd=2,2, Cr=1,3; для миссии 2026 постоянные Ap=4, F10.7=100 sfu. Для сходимости 2018 использован исторический NASA OMNI. Эти значения не являются параметрами Swarm или окончательными характеристиками лётного аппарата.

## Фактически выполненные проверки

- compileall — прошло.
- unittest discover -s tests -v — 144 теста успешно.
- experiments.mission_03.acceptance — 16/16, все PASS на legacy.
- Полный mixed Mission05 F на одном витке (5677 с), 6 ч и 24 ч: две точечные цели и 12 strip участков завершены.
- Сходимость F: 10/5/2,5/1,25/1 с за 6 ч; 1,25 с проходит относительно 1 с по допускам 1 м и 0,001 м/с; шаг 1 с выбран Mission05. Ошибки проецируются в RTN.
- Vizard playback сформирован, размер проверен. GUI визуально не проверен: Vizard.exe и окно Vizard в текущей среде не обнаружены.
- 24 ч — техническая проверка длительной интеграции после раннего завершения заданий; это не повторяющийся поток задач и не ESA-валидация.

Полная таблица и команды: docs/MISSION05_STAGE3_RESULTS.md.

## Артефакты локального запуска

- Один виток с Vizard: results/mission05_hf_orbit_physical_20261129/
- 6 ч F: results/mission05_hf_6h_physical_20261129/
- 24 ч F: results/mission05_full_highfidelity_stress_24h_20261129/
- Сходимость с RTN: results/mission05_orbit_convergence_6h_rtn_20261129/convergence_summary.json
- Сравнение mixed performance: каталоги mission05_full_legacy_orbit_perf_20261129, mission05_full_highfidelity_orbit_perf_20261129, mission05_full_legacy_perf_6h_20261129, mission05_full_highfidelity_perf_6h_20261129 внутри results/.
- Большие результаты не добавлены в Git; компактные метрики сохранены в docs/MISSION05_STAGE3_RESULTS.md.

## Ограничения и открытые пункты

- Визуальная проверка playback в Vizard остаётся недоступной до появления установленного Vizard; файл одного витка подготовлен в %TEMP%/NIRS_Satellite/viz/.
- Шаги 10/5/2,5 с не соответствуют допускам; 1,25 с проходит, production Mission05 оставлен на 1 с.
- Сохраняются временные параметры аппарата/погоды, синтетические цели, частичная ESA-валидация и отсутствие GMAT/Orekit cross-check.
- ESA-порог 500 м на 24 ч не пройден.
- 24-часовой сценарий завершает все задания в начале интервала и далее служит тестом длительной интеграции; он не содержит повторяющегося потока новых задач.
- Новые алгоритмы и математическая оптимизация не реализовывались.

## Запуск в Windows

После fetch/select ветки в GitHub Desktop, из корня репозитория:

- RUN_MISSION05_HIGH_FIDELITY_6H.cmd — полный mixed Mission05 на 6 ч;
- RUN_MISSION05_HIGH_FIDELITY_ORBIT_VIZ.cmd — один виток и playback в %TEMP%/NIRS_Satellite/viz/;
- RUN_MISSION05_ORBIT_CONVERGENCE.cmd — сравнение шага по историческому OMNI;
- CHECK_NIRS.cmd — прежняя контрольная приёмка.

В Vizard нажать Select, выбрать созданный .bin и нажать Start Visualization.

## Следующий этап

Этап IV: обзор реальных научных публикаций и сравнение методов планирования. Сначала библиография, постановки, достоинства/ограничения/сложность и выбор метода; реализацию алгоритмов не начинать до обоснования входов и математической постановки.

Нельзя менять прежние ESA-результаты задним числом, подгонять критерии под результат или считать mission_complete доказательством доставки данных.

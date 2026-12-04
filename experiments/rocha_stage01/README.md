# Этап 01. Расписание одного КА по Rocha et al. (2025)

Независимая реализация на Python 3.13 и HiGHS через SciPy. Входные файлы авторов из [yurerocha/IAEOSSP](https://github.com/yurerocha/IAEOSSP/tree/4eff110d5d6a151f4a591f9b0e3ddf07f0d216ad/benchmark) находятся в `data/benchmark/`, лицензия в `data/LICENSE`, версия, размеры и Git blob SHA-1 в `data/source.json`. Программа проверяет точные байты перед запуском. Таблицы 3 и 4 журнальной версии перенесены в CSV для восьми случаев с одним КА.

## Запуск из корня репозитория

```powershell
python -m pip install -r experiments/rocha_stage01/requirements.txt
python -m unittest discover -s tests -p test_rocha_stage01.py -v
python -m experiments.rocha_stage01.run --setup experiments/rocha_stage01/data/diagnostic_setup.json --output results/rocha_stage01_smoke --instances T200_S1_G1_H1 --seconds 10 --mbh-seconds 18
python -m experiments.rocha_stage01.run --setup experiments/rocha_stage01/data/diagnostic_setup.json --output results/rocha_stage01 --seconds 10 --mbh-seconds 18
python -m experiments.rocha_stage01.report --run results/rocha_stage01 --output results/rocha_stage01/report
```

`--instances` и `--methods` принимают несколько значений. `--gap` задаёт относительный допуск HiGHS. `--fifo-seconds` задаёт отдельный лимит MILP первой фазы FIFO. Журнальный бюджет MBH **3600 с**, поэтому короткий диагностический прогон сопоставляет результаты по качеству расписания. Время и достижение оптимума зависят от компьютера и решателя.

Файл `diagnostic_setup.json` содержит восемь явно указанных предположений о тангаже и времени переориентации. После получения авторских коэффициентов следует передать собственный JSON той же структуры с записанным источником. Числа из такого профиля автоматически попадут в `run_manifest.json`. Оригинальные окна, горизонты, длительность съёмки, ценности и параметры потребления данных и энергии берутся из неизменённых файлов.

| Метод | Постановка и назначение |
|---|---|
| `fifo` | Двухшаговая эвристика Cho, CMSP |
| `fifo_star` | FIFO с учётом тангажа, IAEOSSP |
| `original_full` | Исходная постановка §3, полный граф возможных дуг |
| `improved_full` | Улучшенная постановка §4.2, полный граф |
| `improved_reduced` | Улучшенная постановка с консервативной группировкой близких окон |
| `improved_singleton` | Улучшенная постановка с одиночными фиктивными вершинами, приближение журнального режима |
| `mbh_reduced`, `mbh_singleton` | MBH с применимыми для одного КА окрестностями и соответствующим графом |
| `cms_mip_reduced` | Улучшенная постановка для CMSP, без тангажа |

Каждый JSON содержит расписание, путь, статус и протокол независимой проверки. `summary.csv` содержит итоговую метрику только при успешной проверке по ограничениям выбранной постановки. В поле `candidate_objective` доступна оценка решателя до проверки. Пустое поле при отсутствии расписания в лимит означает отсутствие кандидата. Колонка `original_formulation_violations` дополнительно проверяет улучшенные расписания по исходной постановке. Верхняя граница относится только к решённой постановке и структуре графа. Для FIFO статус, размер MILP и время решателя относятся к фазе выбора потенциальных сеансов связи, а итоговая оценка относится к расписанию после жадной вставки наблюдений.

Таблица и графики из зафиксированного расчёта находятся в [results](results/). Методика, расхождения и ограничения описаны в [ROCHA_STAGE01.md](../../docs/research/ROCHA_STAGE01.md).

## Повторное сравнение MBH

Серию с бюджетом 60 с для восьми случаев и дополнительный прогон самого отстающего сценария можно повторить такими командами.

```powershell
python -m experiments.rocha_stage01.run --setup experiments/rocha_stage01/data/diagnostic_setup.json --output results/rocha_stage01_budget_60 --methods mbh_reduced --seconds 10 --mbh-seconds 60
python -m experiments.rocha_stage01.run --setup experiments/rocha_stage01/data/diagnostic_setup.json --output results/rocha_stage01_budget_120_g2 --instances T400_S1_G2_H2 --methods mbh_reduced --seconds 10 --mbh-seconds 120
python -m experiments.rocha_stage01.budget_study --setup experiments/rocha_stage01/data/diagnostic_setup.json --short experiments/rocha_stage01/results --long results/rocha_stage01_budget_60 --output results/budget_comparison
python -m experiments.rocha_stage01.walkthrough_report --comparison results/budget_comparison/budget-comparison.csv --run results/rocha_stage01_budget_60 --output results/budget_comparison/report
```

[Результаты повторной серии](results/budget60/) · [Подробное объяснение в PDF](../../docs/research/rocha-stage01-walkthrough.pdf)

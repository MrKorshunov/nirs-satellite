# Этап 01. Расписание одного КА по Rocha et al. (2025)

Контрольная версия `rocha-stage01-verified-baseline-v1` подготовлена к приёмке. Основной базовый метод — `mbh_reduced` с улучшенной MILP. `fifo_star` — дополнительный ориентир, обе MILP — математический контроль. [Манифест](control_manifest.json) · [Материалы приёмки](../../docs/research/ROCHA_STAGE01_REVIEW.md) · [Передача этапа 2](../../docs/research/ROCHA_STAGE02_HANDOFF.md)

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

## Контрольная серия и независимая перепроверка

Лимит работы решателя относится к поиску расписания на оригинальном горизонте 24 или 48 ч. Для длинной серии запустите каждый из восьми сценариев в собственную папку. Ниже пример PowerShell с последовательным выполнением. Для параллельного запуска используйте отдельные процессы Python и те же папки. Каждая MILP использует один поток HiGHS с seed 0.

GitHub Actions сначала выполняет проверки, которым не нужны сторонние научные пакеты. Затем CI устанавливает зависимости из закреплённого файла и отдельно выполняет оба набора тестов этапа 01.

```powershell
python -m unittest discover -s tests -q
$setup = 'experiments/rocha_stage01/data/diagnostic_setup.json'
$instances = Get-ChildItem 'experiments/rocha_stage01/data/benchmark' -Filter '*.inst'
foreach ($instance in $instances) {
    $name = $instance.BaseName
    python -m experiments.rocha_stage01.run --setup $setup --instances $name --output "results/audit/milp120/$name" --methods fifo fifo_star original_full improved_full improved_reduced --seconds 120 --fifo-seconds 30
    python -m experiments.rocha_stage01.run --setup $setup --instances $name --output "results/audit/mbh600/$name" --methods mbh_reduced --mbh-seconds 600
    python -m experiments.rocha_stage01.run --setup $setup --instances $name --output "results/audit/mbh3600_repeat/$name" --methods mbh_reduced --mbh-seconds 3600
}
```

Для перепроверки сохранённых результатов распакуйте [schedules.zip](results/audit/schedules.zip) в новую директорию `results/audit-replay`. Пары `NAME=PATH` можно менять, подставляя папки новых запусков. Отдельно указывается первая часовая серия с зафиксированной аномалией времени.

```powershell
Expand-Archive experiments/rocha_stage01/results/audit/schedules.zip results/audit-replay
$root = 'results/audit-replay'
python -m experiments.rocha_stage01.audit_results --setup $setup --notes docs/research/ROCHA_STAGE01_AUDIT.md --output results/audit-verified --series "base18=$root/base18" "mbh60=$root/mbh60" "mbh120=$root/mbh120" "milp120=$root/milp120" "mbh600=$root/mbh600" "mbh3600_interrupted=$root/mbh3600_interrupted" "milp120_interrupted=$root/milp120_interrupted" "mbh3600_repeat=$root/mbh3600_repeat"
```

Экспортёр повторно проверяет расписания и путь по графу, сверяет целевые значения CSV и JSON, помечает превышения времени. В таблице нижняя граница — балл допустимого плана. Верхняя граница относится к указанной модели и графу. В MBH она учитывает только вызовы решателя со всеми свободными дугами. Для FIFO границы вспомогательной задачи первой фазы хранятся отдельно в JSON. В столбцах статуса зафиксировано, что подтвердил решатель.

[Научно-технический разбор](../../docs/research/ROCHA_STAGE01_AUDIT.md) · [PDF](results/audit/rocha-stage01-audit.pdf) · [Сводная таблица](results/audit/comparison.csv) · [Протокол проверки](results/audit/verification.json)

## Контроль внешнего срока

Лимит включает запуск процесса, подготовку модели, поиск и независимую проверку. Результат после срока отбрасывается. Освобождение процесса и экспорт вынесены в отдельные измерения. Для CLI используйте новую или пустую директорию вывода.

```powershell
$setup = 'experiments/rocha_stage01/data/diagnostic_setup.json'
python -m unittest discover -s tests -p 'test_rocha_stage01*.py' -v
python -m experiments.rocha_stage01.run --setup $setup --instances T200_S1_G1_H1 --methods fifo_star improved_reduced --seconds 10 --fifo-seconds 10 --output results/control10
python -m experiments.rocha_stage01.run --setup $setup --instances T400_S1_G2_H2 --methods mbh_reduced --mbh-seconds 60 --output results/control60
python -m experiments.rocha_stage01.run --setup $setup --instances T400_S1_G1_H2 --methods original_full --seconds 120 --output results/control120
python -m experiments.rocha_stage01.diagnose_budget --setup $setup --output results/diagnostic-original.json
python -m experiments.rocha_stage01.final_report --output results/stage01-report-rebuild
```

[Правила измерения](../../docs/research/ROCHA_STAGE01_DEADLINES.md) · [Контрольные записи](results/deadline_controls/) · [Краткий PDF](results/rocha-stage01-instructor-summary.pdf)

> Исторический протокол: синтетические каталоги. Для текущего гражданского номинала см. `docs/research/stage21-real-catalog/README.md`.

# Протокол контрольной серии этапа 2.1

## Исходная серия

Профиль CubeSat 6U закреплён тегом `nirs-cubesat6u-baseline-v1`
(`63570217c4dcf202b4ae1b586d77662bf6349278`). Исходные входы заморожены кодом
`e9f96917ab75ddcceee841aae8cfeb2bea048dfa`. Контрольные архивы E01–E06,
80 расписаний и 62 физических исполнения сохраняются отдельно. Номинал:
43200 с, эпоха 2026-09-22 07:45 UTC, один аппарат, одна станция, точечная
съёмка 1 с, 16 МБ, 192 МБ памяти, 4 Мбит/с, шаг физики 1 с.

## Матрица диагностики

| Фактор | Уровни | Контроль |
|---|---|---|
| Память | 64, 128, 192, 512, 1024, 4096 МБ | Одни окна. Первые три уровня также охвачены исходными прогонами |
| Исключение окон | Применено / снято | Строго один аппарат, операции по-прежнему последовательны |
| Резерв | 0, 33, 66, 99 с | Угловые коэффициенты нулевые. Смешанный резерв равен половине |
| Зависимость от тангажа | 0 и 1 с/град | Двухточечный контроль, отдельно от физического исполнения |
| Число целей | 15, 30, 60, 90, 120 | Вложенные префиксы, пять состояний генератора 600913–600917 |
| Расположение | Разреженное, кластерное, конкурирующее | В каждом типе два каталога по 60 целей |
| Эпоха | 21, 22, 23 сентября 2026 | Одна высота и MLST. Геометрия и условные точки пересчитываются по одному правилу |
| Сложный поиск | E02-B90, E05-05 | Исходные 60 с и контроль 300/600 с. Полный и сокращённый граф, отдельно MBH |
| Динамика привода | 10°, 30°, 50° по X, Y, Z и диагонали | Инерция, регулятор, маховики 6U. Изолированная ступень, 1 с |

В крупной серии каталогов 8 с применяются к FIFO и MBH. Серия типов
и контрольных эпох использует пять сравниваемых реализаций и лимит 12 с.
Сравнения выполняются внутри фиксированного сценария. Один поток HiGHS,
генератор 0. Повторения сравнения формулировок используют раздельные
сохранённые статусы и границы. Лимит относится к стеновому времени;
несколько очередей могут делить процессор. Объём новых физических
прогонов отражается в ведомости отдельно от объёма расчётов планов.

## Критерии

Проверяются значения Z, число и ценность съёмок, объём данных, доставленная
ценность при FIFO-учёте целых продуктов, остаток, память и энергия.
`no_schedule` и `execution_error` сохраняются явно. При `no_schedule`
числовые поля расписания пусты. Нулевое Z допустимого пустого плана
является численным результатом. У FIFO статус `optimal` относится к
вспомогательному отбору окон связи, а итоговый расписанный маршрут
оценивается по собственному пересчёту. Статус `heuristic` MBH сам по себе
фиксирует способ получения плана. Доказательство оптимума может быть
дано отдельным сертификатом.

## Основы воспроизведения

Команды выполняются из корня проекта в Python 3.13, с зависимостями
принятого профиля и переменными `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`.

```text
python -m pip install "bsk[all,examples]==2.12.2" -r science_requirements.txt -r experiments/rocha_stage01/requirements.txt
python -m unittest discover -s tests -p "test_*.py" -v
python -m experiments.stage21.run freeze --legacy-study --root results/stage21
python -m experiments.stage21.run plan --root results/stage21
python -m experiments.stage21.run physics --root results/stage21 --workers 2
python -m experiments.stage21.report --root results/stage21 --out results/stage21_original_summary
python -m experiments.stage21.audit_bounds --input results/stage21/E01-12/planner_inputs.json --out results/stage21-audit/nominal_bounds.json
python -m experiments.stage21.audit_bounds --input results/stage21/E05-05/planner_inputs.json --out results/stage21-audit/rate_bound_05.json --rate-only
python -m experiments.stage21.audit_small --input results/stage21/E01-12/planner_inputs.json --out results/stage21-audit/small_controls.json
python -m experiments.stage21.audit_slew --input results/stage21/E01-12 --out results/stage21-audit/axis_steps
```

Повторить `audit_controls` с группами `nominal`, `memory`, `transitions`,
`difficult`, затем `certificates` и `physical` с нужными `--scenario`.
Ключи `--budget` и `--method` позволяют воспроизводить отдельные планы
группы. Рекомендуются отдельные выходные каталоги для одновременных
повторов одной комбинации. Прогоны `physical` выбирают FIFO и MBH.

```text
python -m experiments.stage21.audit_controls --root results/stage21 --out results/stage21-audit --group certificates
python -m experiments.stage21.audit_controls --root results/stage21 --out results/stage21-audit --group physical --scenario D-M512 --scenario D-SLEW-33 --scenario D-OBS-DURING-TX
python -m experiments.stage21.audit_catalogs --geometry results/stage21/reference/geometry --out results/stage21-audit --group density
python -m experiments.stage21.audit_catalogs --geometry results/stage21/reference/geometry --out results/stage21-audit --group distribution
python -m experiments.stage21.audit_catalogs --geometry results/stage21/reference/geometry --out results/stage21-audit --group epochs
python -m experiments.stage21.audit_results --old results/stage21 --summary results/stage21_original_summary/comparison.json --new results/stage21-audit --out results/stage21-audit-summary
python -m experiments.stage21.audit_figures --old results/stage21 --new results/stage21-audit --summary results/stage21-audit-summary --out results/stage21-audit-summary/figures
```

Для сопоставления с сохранённой серией использовать замороженные входы,
состояние ПО и хеш из соответствующего `supervision.json`. Детальные
маршруты и верхние границы при заданном стеновом лимите могут меняться
между машинами. Для точных сертификатов ограничение поиска решателя
не требуется. Физические прогоны сертификатов используют конкретные
расписания, сохранённые в `nominal_bounds.json`.

## Контрольные выводы

В E01-12 три непустых промежутка между контактами допускают 4, 20 и 4
съёмки с резервом 66 с при большой памяти. Средний промежуток ограничен
12 продуктами с памятью 192 МБ. Свидетельство достигает 20 наблюдений,
320 МБ и Z = 1670 в обеих постановках, затем проходит физический прогон.
При 512 МБ свидетельство достигает 28, 448 МБ и Z = 2048.

В E05-05 после самого раннего наблюдения доступно 67 МБ передачи.
Для четырёх или меньшего числа съёмок Z не выше 101n, для пяти и более
оно не выше 1072 − 155n. MBH реализует Z = 404, то есть достигает
независимой верхней границы. FIFO достигает верхней границы объёма
передачи и имеет отрицательное Z из-за непереданного остатка.

Физическая воспроизводимость ограничена принятыми допущениями. В модели
сил профиль F влияет на орбиту. Внешние возмущающие моменты и отдельная
электрическая модель маховиков отсутствуют. Третья панель описана как
условная пластина, геометрия крепления в модели не задана. Сведения о
доставленной ценности используют явно заданную дисциплину FIFO поверх
скалярного буфера Basilisk.

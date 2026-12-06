# Этап 2 НИРС — принятые формулировки Rocha в физике Mission 05

Контрольная версия `nirs-stage02-integration-v1`, ожидает решения главного куратора. Исходная точка НИР-006, финальная доработка НИР-007, профиль F, один синтетический гражданский КА и основной горизонт 21 600 с.

- [Отчёт преподавателю, PDF](instructor_report.pdf) · [редактируемый исходник](instructor_report.md)
- [Технический отчёт, PDF](technical_report.pdf) · [исходник, спецификация и команды](technical_report.md)
- [Манифест](control_manifest.json) · [критерии приёмки](acceptance.md) · [передача на этап 3](handoff.md)
- [Метрики НИР-007](nir007/run_table.csv) · [контроли и балансы](nir007/control_results.json) · [Сравнение S07](nir007/S07_comparison.json) · [Проверка S04](nir007/S04_inhibit_probe.json)
- [Расписание и факт](nir007/timeline.png) · [память, заряд и объёмы](nir007/resources.png) · [мощности](nir007/power.png)

## Короткое воспроизведение

```text
python -m pip install "bsk[all,examples]==2.12.2" -r science_requirements.txt -r experiments/rocha_stage01/requirements.txt
python -m experiments.stage02_integration.prepare_data
python -m experiments.stage02_integration.slew_control --verify-policy --output results/stage02/slew_controls
python -m experiments.stage02_integration.run --case S01 --budget 60 --methods fifo_star mbh_reduced original_full improved_full --output results/stage02/S01
python -m experiments.stage02_integration.run --case S07 --budget 60 --output results/stage02/S07
python -m experiments.stage02_integration.verify results/stage02 --cases S01 S07
```

Команды запускаются из корня репозитория. S02–S06 выполняются аналогично S07 с соответствующим именем каталога. Для полного протокола опустите `--cases` у валидатора. Точные исходные журналы находятся в архиве, указанном в манифесте. В новом архиве находятся `nir007-final/` и `nir007-slew/`. Таблицы EOP заменяются только при намеренном переходе на другой снимок, а для воспроизведения сверяется SHA-256. Серия GitHub Actions публикует отдельный комплект телеметрии с Linux, стендовые запуски с Windows зафиксированы своими хешами.

Предыдущую серию можно сверить по [снимку при НИР-007](https://github.com/MrKorshunov/nirs-satellite/tree/3062450e45dd3cb6271bb6574be1b15a23aa8668/docs/research/stage02). Таблицы и графики новой серии формируются из разархивированных каталогов следующей командой.

```text
python docs/research/stage02/build_nir007.py nir007-final docs/research/stage02/evidence/S07.json nir007-slew docs/research/stage02/nir007
```

Для создания PDF запустите `python docs/research/stage02/render_report.py` с указанием исходных Markdown-файлов. Требуется ReportLab 4.4.9 и Arial или DejaVu Sans.

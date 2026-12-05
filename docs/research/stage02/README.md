# Этап 2 НИРС — принятые формулировки Rocha в физике Mission 05

Контрольная версия `nirs-stage02-integration-v1`, ожидает решения главного куратора. Исходная точка НИР-006, профиль F, один синтетический гражданский КА и основной горизонт 21 600 с.

- [Отчёт преподавателю, PDF](instructor_report.pdf) · [редактируемый исходник](instructor_report.md)
- [Технический отчёт, PDF](technical_report.pdf) · [исходник, спецификация и команды](technical_report.md)
- [Манифест](control_manifest.json) · [критерии приёмки](acceptance.md) · [передача на этап 3](handoff.md)
- [Контрольные метрики](run_table.csv) · [данные запусков S01–S07](evidence/) · [регрессии и балансы](regression.json)
- [Расписание и факт](timeline.png) · [память, заряд и объёмы](resources.png) · [мощности](power.png)

## Короткое воспроизведение

```text
python -m pip install "bsk[all,examples]==2.12.2" -r science_requirements.txt -r experiments/rocha_stage01/requirements.txt
python -m experiments.stage02_integration.prepare_data
python -m experiments.stage02_integration.run --case S01 --budget 60 --methods fifo_star mbh_reduced original_full improved_full --output results/stage02/S01
python -m experiments.stage02_integration.run --case S07 --budget 60 --output results/stage02/S07
python -m experiments.stage02_integration.verify results/stage02 --cases S01 S07
```

Команды запускаются из корня репозитория. S02–S06 выполняются аналогично S07 с соответствующим именем каталога. Для полного протокола опустите `--cases` у валидатора. Точные исходные журналы находятся в архиве, указанном в манифесте. Путь `stage02-clock/` внутри архива пригоден как вход для `build_evidence.py`. Таблицы EOP заменяются только при намеренном переходе на другой снимок, а для воспроизведения сверяется SHA-256. Серия GitHub Actions публикует отдельный комплект телеметрии с Linux, стендовые запуски с Windows зафиксированы своими хешами.

Графики воспроизводятся командой `python docs/research/stage02/build_evidence.py results/stage02 docs/research/stage02`. Для PDF запустите `python docs/research/stage02/render_report.py` с указанием исходных Markdown-файлов. Требуется ReportLab 4.4.9 и Arial или DejaVu Sans.

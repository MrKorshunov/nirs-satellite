"""Build the portable, anonymized Stage 2.1 result workbook from verified Actions records."""
import csv
import hashlib
import json
from pathlib import Path
from statistics import median
from zipfile import ZIP_DEFLATED, ZipFile

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter


SOURCE = Path("docs/research/stage21-final-comparison/results")
OUTPUT = Path("results/stage21-workbook")
WORKBOOK = "NIRS_stage21_final_results.xlsx"
LABELS = {
    "scenario": "Сценарий", "method": "Метод", "catalog_seed": "Последовательность", "catalog_size": "Заявок",
    "horizon_h": "Горизонт, ч", "memory_limit_mb": "Предел памяти, МБ", "rate_mbit_s": "Связь, Мбит/с",
    "quota_wh": "Квота, Вт·ч", "available_targets": "Доступно целей", "available_value": "Доступная ценность",
    "optical_windows": "Оптические окна", "contact_windows": "Окна связи", "mathematical_status": "Математика",
    "physical_status": "Физический статус", "execution_status": "Исполнение", "plan_observations": "План съёмок",
    "actual_observations": "Факт съёмок", "plan_value": "Ценность по плану", "actual_value": "Ценность съёмок",
    "plan_z": "План Z", "actual_z": "Факт Z", "generated_mb": "Получено, МБ", "delivered_mb": "Передано, МБ",
    "remaining_mb": "Остаток, МБ", "peak_memory_mb": "Пик буфера, МБ", "delivered_products": "Целые продукты",
    "partial_products": "Частичные продукты", "undelivered_products": "Без пакетов", "delivered_value": "Доставленная ценность",
    "native_solver_status": "Статус решателя", "worker_status": "Процесс", "worker_reason": "Причина остановки",
    "native_full_optimum": "Собственное доказательство", "full_optimum": "Подтверждённый оптимум",
    "shared_full_upper": "Общая граница Z", "certified_upper": "Граница Z", "certified_bound_scope": "Область границы",
    "certified_absolute_gap": "Абсолютный разрыв", "certified_relative_gap": "Относительный разрыв",
    "planning_s": "Планирование, с", "graph_build_s": "Построение графа, с", "graph_nodes": "Вершины",
    "graph_arcs": "Дуги", "physical_process_s": "Симуляция, с", "battery_initial_wh": "Начальный заряд, Вт·ч",
    "battery_min_wh": "Минимум заряда, Вт·ч", "battery_final_wh": "Конечный заряд, Вт·ч",
    "solar_wh": "Генерация, Вт·ч", "bus_wh": "Шина, Вт·ч", "imager_wh": "Камера, Вт·ч",
    "radio_wh": "Передатчик, Вт·ч", "losses_wh": "Потери, Вт·ч", "capacity_spill_wh": "Отсечка ёмкости, Вт·ч",
    "math_energy_remaining_wh": "Остаток квоты, Вт·ч", "information_residual_bits": "Невязка данных, бит",
    "energy_residual_j": "Невязка энергии, Дж", "wheel_speed_rpm": "Скорость маховиков, об/мин",
    "wheel_torque_nm": "Момент маховиков, Н·м", "deviation_reasons": "Отклонения", "resource_flags": "Проверки ресурсов",
    "input_sha256": "SHA-256 входа", "url": "Журнал GitHub Actions",
}
TEXT_FIELDS = {"scenario", "method", "mathematical_status", "execution_status", "physical_status",
               "native_solver_status", "worker_status", "worker_reason", "certified_bound_scope",
               "input_sha256", "url", "resource_flags", "deviation_reasons"}
BOOLEAN_FIELDS = {"native_full_optimum", "full_optimum"}
GRAPH = ("scenario", "method", "horizon_h", "graph_nodes", "graph_arcs", "plan_z", "certified_upper",
         "certified_bound_scope", "certified_absolute_gap", "native_solver_status", "planning_s", "url")
QUALITY = ("scenario", "method", "horizon_h", "available_targets", "actual_observations", "actual_value",
           "actual_z", "peak_memory_mb", "delivered_mb", "delivered_products", "delivered_value", "battery_min_wh", "url")


def scalar(field, value):
    if not value:
        return None
    if field in TEXT_FIELDS:
        return value
    if field in BOOLEAN_FIELDS:
        if value not in ("true", "false"):
            raise ValueError(f"{field}: invalid boolean")
        return value == "true"
    return int(value) if value.lstrip("-").isdigit() else float(value)


def styled(sheet, header, rows):
    sheet.append(header)
    for row in rows:
        sheet.append(list(row))
    sheet.freeze_panes = "C2" if len(header) > 2 else "A2"
    sheet.sheet_view.showGridLines = False
    sheet.auto_filter.ref = sheet.dimensions
    sheet.row_dimensions[1].height = 30
    for cell in sheet[1]:
        cell.font = Font(name="Aptos", color="FFFFFF", bold=True)
        cell.fill = PatternFill("solid", fgColor="30506A")
        cell.alignment = Alignment(vertical="center", wrap_text=True)
    for row in sheet.iter_rows(min_row=2):
        for cell in row:
            if row[0].row % 2 == 0:
                cell.fill = PatternFill("solid", fgColor="EDF4F7")
            if isinstance(cell.value, float):
                cell.number_format = "0.########"
            if isinstance(cell.value, str) and cell.value.startswith("https://"):
                cell.hyperlink = cell.value
                cell.font = Font(color="245070", underline="single")
    for col, label in enumerate(header, 1):
        widths = (len(str(cell.value or "")) for (cell,) in sheet.iter_rows(min_row=2, max_row=min(34, sheet.max_row), min_col=col, max_col=col))
        sheet.column_dimensions[get_column_letter(col)].width = min(44, max(14, len(label)+3, max(widths, default=0)+2))


def write_data_sheet(book, label, rows, columns):
    styled(book.create_sheet(label), [LABELS[column] for column in columns],
           ([record[column] for column in columns] for record in rows))


def main():
    with (SOURCE / "attempts.csv").open("r", encoding="utf-8-sig", newline="") as stream:
        r = csv.DictReader(stream)
        columns = r.fieldnames
        if set(columns) != LABELS.keys():
            raise ValueError("Unexpected columns")
        rows = [{field: scalar(field, value) for field, value in raw.items()} for raw in r]
    metadata = json.loads((SOURCE / "archive-index.json").read_text(encoding="utf-8"))
    results = json.loads((SOURCE / "verification.json").read_text(encoding="utf-8"))
    signatures = {(r["scenario"], r["method"]) for r in rows}
    if not len(rows) == len(signatures) == results["attempts"] == 216 or results["verification_errors"]:
        raise ValueError("Incomplete or inconsistent experimental program")
    for field in ("observations", "energy", "physical"):
        if field not in results["counts"]:
            raise ValueError(f"Missing verification count {field}")

    book = Workbook()
    summary = book.active
    summary.title = "Сводка"
    case_summary = []
    for h in (6, 12):
        for size in (60, 120, 240):
            for method in ("fifo", "fifo_star", "original_full", "improved_full", "mbh_reduced"):
                given = [x for x in rows if x["horizon_h"] == h and x["catalog_size"] == size
                         and x["scenario"].startswith("civil-") and x["method"] == method
                         and x["actual_z"] is not None]
                if given:
                    case_summary.append([h, size, method, len(given),
                                         *(median(x[key] for x in given) for key in
                                           ("actual_observations", "actual_value", "actual_z", "delivered_value"))])
    styled(summary, ("Горизонт, ч", "Заявок", "Метод", "Физических прогонов", "Медиана съёмок",
                     "Медиана ценности", "Медиана Z", "Медиана доставки"), case_summary)
    write_data_sheet(book, "Ведомость", rows, columns)
    write_data_sheet(book, "Номинал", [r for r in rows if r["scenario"].startswith("civil-20260922-240-")], QUALITY)
    write_data_sheet(book, "Каталоги", [r for r in rows if r["scenario"].startswith("civil-")], QUALITY)
    write_data_sheet(book, "Ресурсы", [r for r in rows if r["scenario"].startswith(("memory-", "rate-", "quota-", "energy-"))],
                     (*QUALITY[:3], "memory_limit_mb", "rate_mbit_s", "quota_wh", *QUALITY[3:-1],
                      "math_energy_remaining_wh", "url"))
    write_data_sheet(book, "Граф", [r for r in rows if r["scenario"].startswith("graph-")], GRAPH)
    styled(book.create_sheet("Исходные ZIP"), ("Объект", "Размер, байт", "SHA-256", "Доступен до UTC", "Ссылка"),
           ((r["name"], r["size_in_bytes"], r["digest"], r["expires_at"], r["url"]) for r in metadata["archives"]))

    OUTPUT.mkdir(parents=True, exist_ok=True)
    book.save(OUTPUT / WORKBOOK)
    with (OUTPUT / "NIRS_stage21_full_attempts.json").open("w", encoding="utf-8") as file:
        json.dump(rows, file, ensure_ascii=False, indent=2, allow_nan=False)
        file.write("\n")
    checked = load_workbook(OUTPUT / WORKBOOK, read_only=True, data_only=True)
    assert sum(1 for _ in checked["Ведомость"].values) == 217
    assert sum(1 for _ in checked["Номинал"].values) == 11
    checked.close()

    sources = {"NIRS_stage21_full_attempts.csv": SOURCE / "attempts.csv",
               "NIRS_stage21_full_attempts.json": OUTPUT / "NIRS_stage21_full_attempts.json",
               "NIRS_stage21_archive_index.json": SOURCE / "archive-index.json",
               "NIRS_stage21_verification.json": SOURCE / "verification.json",
               "RESULTS_RU.md": SOURCE / "RESULTS_RU.md", WORKBOOK: OUTPUT / WORKBOOK}
    sources["NIRS_stage21_catalog_structure.csv"] = SOURCE / "catalog-structure.csv"
    figures = sorted((SOURCE / "figures").glob("*.svg"))
    if len(figures) != 3:
        raise ValueError("Expected three technical figures")
    for figure in figures:
        sources[f"figures/{figure.name}"] = figure
    hashes = {name: hashlib.sha256(path.read_bytes()).hexdigest() for name, path in sources.items()}
    for name in ("NIRS_stage21_full_attempts.csv", "NIRS_stage21_archive_index.json", "NIRS_stage21_verification.json", "RESULTS_RU.md"):
        (OUTPUT / name).write_bytes(sources[name].read_bytes())
    (OUTPUT / "figures").mkdir(exist_ok=True)
    for figure in figures:
        (OUTPUT / "figures" / figure.name).write_bytes(figure.read_bytes())
    (OUTPUT / "NIRS_stage21_catalog_structure.csv").write_bytes(sources["NIRS_stage21_catalog_structure.csv"].read_bytes())
    path = OUTPUT / "NIRS_stage21_experimental_evidence.zip"
    with ZipFile(path, "w", ZIP_DEFLATED) as archive:
        for name, source in sources.items():
            archive.write(source, name)
        archive.writestr("checksums.json", json.dumps(hashes, indent=2) + "\n")
    with ZipFile(path) as archive:
        assert archive.testzip() is None
        for name, expected in hashes.items():
            assert hashlib.sha256(archive.read(name)).hexdigest() == expected
    print(json.dumps(results, ensure_ascii=False))


if __name__ == "__main__":
    main()

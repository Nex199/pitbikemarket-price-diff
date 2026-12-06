#!/usr/bin/env python3
"""Сравнение текущего каталога и нового прайса поставщика (CSV)."""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Iterable


@dataclass(frozen=True)
class CatalogItem:
    sku: str
    price: Decimal
    stock: Decimal
    line_no: int
    raw_line: str


@dataclass(frozen=True)
class PriceItem:
    sku: str
    name: str
    pack_price: Decimal
    pack_size: Decimal
    pack_stock: Decimal
    unit_price: Decimal
    unit_stock: Decimal
    line_no: int
    raw_line: str


@dataclass(frozen=True)
class RowIssue:
    source: str
    line_no: int
    sku: str
    reason: str
    raw_line: str


@dataclass(frozen=True)
class ConflictIssue:
    sku: str
    reason: str
    items: list[PriceItem]


@dataclass(frozen=True)
class NewProduct:
    sku: str
    name: str
    unit_price: Decimal
    unit_stock: Decimal
    available_for_publish: bool
    source_lines: list[int]
    duplicate_collapsed: bool


@dataclass(frozen=True)
class UpdatedProduct:
    sku: str
    name: str
    old_price: Decimal
    new_price: Decimal
    price_diff: Decimal
    old_stock: Decimal
    new_stock: Decimal
    stock_diff: Decimal
    available_for_publish: bool
    source_lines: list[int]
    duplicate_collapsed: bool


@dataclass(frozen=True)
class UnchangedProduct:
    sku: str
    name: str
    price: Decimal
    stock: Decimal
    available_for_publish: bool
    source_lines: list[int]
    duplicate_collapsed: bool


@dataclass(frozen=True)
class ComparisonResult:
    new_items: list[NewProduct]
    updated_items: list[UpdatedProduct]
    unchanged_items: list[UnchangedProduct]
    missing_in_price: list[CatalogItem]
    conflicts: list[ConflictIssue]
    errors: list[RowIssue]


def normalize_sku(raw_sku: str) -> str:
    """Приводит артикул к единому виду: убирает пробелы и переводит в верхний регистр."""
    return " ".join(raw_sku.strip().split()).upper()


def parse_decimal(raw_value: str) -> Decimal:
    """Парсит число с точкой или запятой без float-погрешностей."""
    cleaned = raw_value.strip().replace("\u00a0", "").replace(" ", "").replace(",", ".")
    if not cleaned:
        raise InvalidOperation("empty")
    value = Decimal(cleaned)
    if not value.is_finite():
        raise InvalidOperation("non-finite")
    return value


def format_decimal(value: Decimal) -> str:
    """Форматирует Decimal без лишних нулей после запятой."""
    normalized = value.normalize()
    text = format(normalized, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def format_signed(value: Decimal) -> str:
    """Форматирует разницу со знаком + / -."""
    if value > 0:
        return f"+{format_decimal(value)}"
    return format_decimal(value)


def detect_delimiter(sample_lines: Iterable[str]) -> str:
    """Определяет разделитель CSV (по умолчанию ';')."""
    for line in sample_lines:
        stripped = line.strip()
        if not stripped:
            continue
        if ";" in stripped:
            return ";"
        if "\t" in stripped:
            return "\t"
        if "," in stripped:
            return ","
    return ";"


def is_header_row(row: list[str], expected_first_col_keywords: tuple[str, ...]) -> bool:
    """Проверяет, является ли первая непустая строка заголовком CSV."""
    if not row:
        return False
    first = row[0].strip().lower()
    return any(keyword in first for keyword in expected_first_col_keywords)


def decode_csv_text(path: Path) -> str:
    """Читает CSV с fallback кодировок: UTF-8 (с BOM) -> Windows-1251."""
    raw_bytes = path.read_bytes()
    for encoding in ("utf-8-sig", "cp1251"):
        try:
            return raw_bytes.decode(encoding)
        except UnicodeDecodeError:
            continue
    raise ValueError(f"Не удалось декодировать файл {path} (ожидался UTF-8 или Windows-1251)")


def read_csv_rows(path: Path) -> list[tuple[int, str, list[str]]]:
    """Читает непустые записи CSV (включая многострочные ячейки в кавычках)."""
    raw_text = decode_csv_text(path)
    raw_lines = raw_text.splitlines()
    delimiter = detect_delimiter(raw_lines)

    rows: list[tuple[int, str, list[str]]] = []
    stream = io.StringIO(raw_text, newline="")
    reader = csv.reader(stream, delimiter=delimiter)

    while True:
        start_line = reader.line_num + 1
        try:
            parsed = next(reader)
        except StopIteration:
            break
        end_line = reader.line_num
        if not parsed or not any(cell.strip() for cell in parsed):
            continue
        raw_record = "\\n".join(raw_lines[start_line - 1 : end_line])
        rows.append((start_line, raw_record, parsed))

    return rows


def load_catalog(path: Path) -> tuple[dict[str, CatalogItem], list[RowIssue]]:
    """Загружает текущий каталог (артикул;цена за штуку;остаток в штуках)."""
    rows = read_csv_rows(path)
    items: dict[str, CatalogItem] = {}
    errors: list[RowIssue] = []

    for idx, (line_no, raw_line, cols) in enumerate(rows):
        if idx == 0 and is_header_row(cols, ("артикул", "sku", "article")):
            continue

        if len(cols) != 3:
            errors.append(
                RowIssue(
                    source="catalog",
                    line_no=line_no,
                    sku=normalize_sku(cols[0]) if cols else "",
                    reason=f"Ожидалось 3 колонки, получено {len(cols)}",
                    raw_line=raw_line,
                )
            )
            continue

        sku = normalize_sku(cols[0])
        if not sku:
            errors.append(RowIssue("catalog", line_no, "", "Пустой артикул", raw_line))
            continue

        try:
            price = parse_decimal(cols[1])
        except InvalidOperation:
            errors.append(RowIssue("catalog", line_no, sku, "Некорректная или пустая цена", raw_line))
            continue

        try:
            stock = parse_decimal(cols[2])
        except InvalidOperation:
            errors.append(RowIssue("catalog", line_no, sku, "Некорректный или пустой остаток", raw_line))
            continue

        if price <= 0:
            errors.append(RowIssue("catalog", line_no, sku, "Цена должна быть больше 0", raw_line))
            continue
        if stock < 0:
            errors.append(RowIssue("catalog", line_no, sku, "Остаток не может быть отрицательным", raw_line))
            continue

        candidate = CatalogItem(sku=sku, price=price, stock=stock, line_no=line_no, raw_line=raw_line)
        if sku in items:
            prev = items[sku]
            if (prev.price, prev.stock) != (candidate.price, candidate.stock):
                errors.append(
                    RowIssue(
                        "catalog",
                        line_no,
                        sku,
                        f"Конфликтующий дубль в каталоге (ранее строка {prev.line_no})",
                        raw_line,
                    )
                )
            continue
        items[sku] = candidate

    return items, errors


def load_price(path: Path) -> tuple[dict[str, list[PriceItem]], list[RowIssue]]:
    """Загружает прайс поставщика и пересчитывает цену и остаток в штуки."""
    rows = read_csv_rows(path)
    grouped: dict[str, list[PriceItem]] = {}
    errors: list[RowIssue] = []

    for idx, (line_no, raw_line, cols) in enumerate(rows):
        if idx == 0 and is_header_row(cols, ("артикул", "sku", "article")):
            continue

        if len(cols) != 5:
            errors.append(
                RowIssue(
                    source="price",
                    line_no=line_no,
                    sku=normalize_sku(cols[0]) if cols else "",
                    reason=f"Ожидалось 5 колонок, получено {len(cols)}",
                    raw_line=raw_line,
                )
            )
            continue

        sku = normalize_sku(cols[0])
        name = " ".join(cols[1].strip().split())
        if not sku:
            errors.append(RowIssue("price", line_no, "", "Пустой артикул", raw_line))
            continue
        if not name:
            errors.append(RowIssue("price", line_no, sku, "Пустое название товара", raw_line))
            continue

        try:
            pack_price = parse_decimal(cols[2])
        except InvalidOperation:
            errors.append(RowIssue("price", line_no, sku, "Пустая или некорректная цена упаковки", raw_line))
            continue

        try:
            pack_size = parse_decimal(cols[3])
        except InvalidOperation:
            errors.append(RowIssue("price", line_no, sku, "Пустое или некорректное кол-во штук в упаковке", raw_line))
            continue

        try:
            pack_stock = parse_decimal(cols[4])
        except InvalidOperation:
            errors.append(RowIssue("price", line_no, sku, "Пустой или некорректный остаток упаковок", raw_line))
            continue

        if pack_price <= 0:
            errors.append(RowIssue("price", line_no, sku, "Цена упаковки должна быть больше 0", raw_line))
            continue
        if pack_size <= 0:
            errors.append(RowIssue("price", line_no, sku, "Нулевое или отрицательное кол-во штук в упаковке", raw_line))
            continue
        if pack_stock < 0:
            errors.append(RowIssue("price", line_no, sku, "Остаток упаковок не может быть отрицательным", raw_line))
            continue

        unit_price = (pack_price / pack_size).quantize(Decimal("0.01"))
        unit_stock = pack_stock * pack_size

        item = PriceItem(
            sku=sku,
            name=name,
            pack_price=pack_price,
            pack_size=pack_size,
            pack_stock=pack_stock,
            unit_price=unit_price,
            unit_stock=unit_stock,
            line_no=line_no,
            raw_line=raw_line,
        )
        grouped.setdefault(sku, []).append(item)

    return grouped, errors


def deduplicate_signature(item: PriceItem) -> tuple[str, Decimal, Decimal]:
    """Ключ эквивалентности после нормализации и пересчёта в штуки."""
    return (item.name.lower(), item.unit_price, item.unit_stock)


def compare_catalog_and_price(catalog_path: Path, price_path: Path) -> ComparisonResult:
    """Сравнивает каталог и прайс, распределяя позиции по категориям и проверкам."""
    catalog, catalog_errors = load_catalog(catalog_path)
    grouped_price, price_errors = load_price(price_path)
    all_errors = catalog_errors + price_errors
    error_skus_in_price = {err.sku for err in price_errors if err.sku}

    new_items: list[NewProduct] = []
    updated_items: list[UpdatedProduct] = []
    unchanged_items: list[UnchangedProduct] = []
    conflicts: list[ConflictIssue] = []
    processed_skus: set[str] = set()

    for sku, candidates in grouped_price.items():
        # Если по этому же артикулу в прайсе уже была битая строка, не обновляем вслепую
        if sku in error_skus_in_price:
            conflicts.append(
                ConflictIssue(
                    sku=sku,
                    reason="У артикула есть как валидные строки, так и строки с ошибками",
                    items=candidates,
                )
            )
            processed_skus.add(sku)
            continue

        unique_signatures = {deduplicate_signature(c) for c in candidates}
        if len(unique_signatures) > 1:
            conflicts.append(
                ConflictIssue(
                    sku=sku,
                    reason="Конфликтующие дубли в прайсе (отличаются цена, остаток или название)",
                    items=candidates,
                )
            )
            processed_skus.add(sku)
            continue

        representative = candidates[0]
        source_lines = [c.line_no for c in candidates]
        duplicate_collapsed = len(candidates) > 1
        available = representative.unit_stock > 0
        processed_skus.add(sku)

        if sku not in catalog:
            new_items.append(
                NewProduct(
                    sku=sku,
                    name=representative.name,
                    unit_price=representative.unit_price,
                    unit_stock=representative.unit_stock,
                    available_for_publish=available,
                    source_lines=source_lines,
                    duplicate_collapsed=duplicate_collapsed,
                )
            )
            continue

        existing = catalog[sku]
        price_diff = representative.unit_price - existing.price
        stock_diff = representative.unit_stock - existing.stock

        if price_diff == 0 and stock_diff == 0:
            unchanged_items.append(
                UnchangedProduct(
                    sku=sku,
                    name=representative.name,
                    price=representative.unit_price,
                    stock=representative.unit_stock,
                    available_for_publish=available,
                    source_lines=source_lines,
                    duplicate_collapsed=duplicate_collapsed,
                )
            )
        else:
            updated_items.append(
                UpdatedProduct(
                    sku=sku,
                    name=representative.name,
                    old_price=existing.price,
                    new_price=representative.unit_price,
                    price_diff=price_diff,
                    old_stock=existing.stock,
                    new_stock=representative.unit_stock,
                    stock_diff=stock_diff,
                    available_for_publish=available,
                    source_lines=source_lines,
                    duplicate_collapsed=duplicate_collapsed,
                )
            )

    missing_in_price = [
        item
        for sku, item in catalog.items()
        if sku not in processed_skus and sku not in error_skus_in_price
    ]

    return ComparisonResult(
        new_items=new_items,
        updated_items=updated_items,
        unchanged_items=unchanged_items,
        missing_in_price=missing_in_price,
        conflicts=conflicts,
        errors=all_errors,
    )


def format_report(result: ComparisonResult) -> str:
    """Формирует читаемый текстовый отчёт."""
    lines: list[str] = []
    lines.append("=== ОТЧЁТ ПО СВЕРКЕ ПРАЙСА ПОСТАВЩИКА ===")
    lines.append(
        f"Итого: новых={len(result.new_items)}, изменений={len(result.updated_items)}, "
        f"без изменений={len(result.unchanged_items)}, конфликтов={len(result.conflicts)}, "
        f"ошибок={len(result.errors)}, нет в прайсе={len(result.missing_in_price)}"
    )
    lines.append("")

    lines.append("1. НОВЫЕ ПОЗИЦИИ:")
    if not result.new_items:
        lines.append("  - нет")
    for item in result.new_items:
        pub = "доступен для публикации" if item.available_for_publish else "НЕДОСТУПЕН для публикации (нулевой остаток)"
        dup = f" [дубль учтён 1 раз: строки {', '.join(map(str, item.source_lines))}]" if item.duplicate_collapsed else f" [строка {item.source_lines[0]}]"
        lines.append(
            f"  - {item.sku} ({item.name}): {format_decimal(item.unit_price)} руб/шт, "
            f"остаток {format_decimal(item.unit_stock)} шт | {pub}{dup}"
        )
    lines.append("")

    lines.append("2. ИЗМЕНЕНИЯ ЦЕНЫ И/ИЛИ НАЛИЧИЯ:")
    if not result.updated_items:
        lines.append("  - нет")
    for item in result.updated_items:
        pub = "доступен для публикации" if item.available_for_publish else "НЕДОСТУПЕН для публикации (нулевой остаток)"
        dup = f" [одинаковый дубль учтён 1 раз: строки {', '.join(map(str, item.source_lines))}]" if item.duplicate_collapsed else f" [строка {item.source_lines[0]}]"
        lines.append(
            f"  - {item.sku} ({item.name}): "
            f"цена {format_decimal(item.old_price)} -> {format_decimal(item.new_price)} руб ({format_signed(item.price_diff)}), "
            f"остаток {format_decimal(item.old_stock)} -> {format_decimal(item.new_stock)} шт ({format_signed(item.stock_diff)}) "
            f"| {pub}{dup}"
        )
    lines.append("")

    lines.append("3. БЕЗ ИЗМЕНЕНИЙ:")
    if not result.unchanged_items:
        lines.append("  - нет")
    for item in result.unchanged_items:
        pub = "доступен для публикации" if item.available_for_publish else "НЕДОСТУПЕН для публикации (нулевой остаток)"
        lines.append(
            f"  - {item.sku} ({item.name}): {format_decimal(item.price)} руб/шт, "
            f"{format_decimal(item.stock)} шт | {pub} [строка {', '.join(map(str, item.source_lines))}]"
        )
    lines.append("")

    lines.append("4. ТРЕБУЮТ ПРОВЕРКИ И ОШИБКИ:")
    if not result.conflicts and not result.errors:
        lines.append("  - нет")
    for conflict in result.conflicts:
        lines.append(f"  - [КОНФЛИКТ] {conflict.sku}: {conflict.reason}")
        for row in conflict.items:
            lines.append(
                f"      строка {row.line_no}: \"{row.raw_line}\" "
                f"(за шт: {format_decimal(row.unit_price)} руб, {format_decimal(row.unit_stock)} шт)"
            )
    for err in result.errors:
        sku_label = err.sku or "<без артикула>"
        lines.append(
            f"  - [ОШИБКА | {err.source}] {sku_label} (строка {err.line_no}): "
            f"{err.reason} | исходная строка: \"{err.raw_line}\""
        )

    if result.missing_in_price:
        lines.append("")
        lines.append("5. ЕСТЬ В КАТАЛОГЕ, НО ОТСУТСТВУЮТ В НОВОМ ПРАЙСЕ:")
        for item in result.missing_in_price:
            lines.append(
                f"  - {item.sku}: текущая цена {format_decimal(item.price)} руб, "
                f"остаток {format_decimal(item.stock)} шт [строка каталога {item.line_no}]"
            )

    return "\n".join(lines)


def serialize_json(result: ComparisonResult) -> str:
    """Сериализует отчёт в JSON (Decimal -> str/float-safe)."""
    def default(obj: object) -> str:
        if isinstance(obj, Decimal):
            return format_decimal(obj)
        raise TypeError(f"Unsupported type: {type(obj)}")

    return json.dumps(asdict(result), ensure_ascii=False, indent=2, default=default)


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Сравнение текущего каталога и нового прайса поставщика (CSV)."
    )
    parser.add_argument(
        "catalog",
        nargs="?",
        default="catalog.csv",
        help="Путь к CSV текущего каталога (по умолчанию: catalog.csv)",
    )
    parser.add_argument(
        "price",
        nargs="?",
        default="price.csv",
        help="Путь к CSV прайса поставщика (по умолчанию: price.csv)",
    )
    parser.add_argument(
        "--json",
        dest="json_out",
        default=None,
        help="Необязательный путь для сохранения отчёта в JSON",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv if argv is not None else sys.argv[1:])
    catalog_path = Path(args.catalog)
    price_path = Path(args.price)

    if not catalog_path.is_file():
        print(f"Ошибка: файл каталога не найден: {catalog_path}", file=sys.stderr)
        return 1
    if not price_path.is_file():
        print(f"Ошибка: файл прайса не найден: {price_path}", file=sys.stderr)
        return 1

    result = compare_catalog_and_price(catalog_path, price_path)
    print(format_report(result))

    if args.json_out:
        Path(args.json_out).write_text(serialize_json(result), encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Автотесты для проверки логики сверки каталога и прайса поставщика."""

from __future__ import annotations

import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

from compare_prices import compare_catalog_and_price, format_report


SAMPLE_CATALOG = """PBM-101;240;6
PBM-205;220;2
PBM-310;1050;4
PBM-410;900;3
PBM-520;1450;2
PBM-700;600;8
"""

SAMPLE_PRICE = """pbm-101 ;Свеча;260;1;9
PBM-205;Трос;2400;10;2
PBM-310;Цепь;1100;1;5
PBM-310;Цепь;1180;1;5
PBM-410;Колодки;900;1;0
PBM-520;Звезда;;1;3
PBM-700;Фильтр;600;1;8
PBM-810;Грипсы;1790;1;4
PBM-820;Рычаг;300;0;3
PBM-101;Свеча;260;1;9
"""


class ComparePricesTest(unittest.TestCase):
    def _run_on_strings(self, catalog_text: str, price_text: str):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cat_path = tmp_dir / "catalog.csv"
            price_path = tmp_dir / "price.csv"
            cat_path.write_text(catalog_text, encoding="utf-8")
            price_path.write_text(price_text, encoding="utf-8")
            return compare_catalog_and_price(cat_path, price_path)

    def test_sample_dataset_all_cases(self) -> None:
        result = self._run_on_strings(SAMPLE_CATALOG, SAMPLE_PRICE)

        # Новые позиции
        self.assertEqual([item.sku for item in result.new_items], ["PBM-810"])
        self.assertEqual(result.new_items[0].unit_price, Decimal("1790.00"))
        self.assertEqual(result.new_items[0].unit_stock, Decimal("4"))
        self.assertTrue(result.new_items[0].available_for_publish)

        # Изменения (дубль pbm-101 / PBM-101 учтён 1 раз, PBM-205 пересчитан из упаковки, PBM-410 помечен недоступным)
        updated_by_sku = {item.sku: item for item in result.updated_items}
        self.assertEqual(set(updated_by_sku.keys()), {"PBM-101", "PBM-205", "PBM-410"})

        pbm101 = updated_by_sku["PBM-101"]
        self.assertTrue(pbm101.duplicate_collapsed)
        self.assertEqual(pbm101.source_lines, [1, 10])
        self.assertEqual(pbm101.price_diff, Decimal("20.00"))
        self.assertEqual(pbm101.stock_diff, Decimal("3"))
        self.assertTrue(pbm101.available_for_publish)

        pbm205 = updated_by_sku["PBM-205"]
        self.assertEqual(pbm205.new_price, Decimal("240.00"))
        self.assertEqual(pbm205.new_stock, Decimal("20"))
        self.assertEqual(pbm205.price_diff, Decimal("20.00"))
        self.assertEqual(pbm205.stock_diff, Decimal("18"))

        pbm410 = updated_by_sku["PBM-410"]
        self.assertEqual(pbm410.price_diff, Decimal("0.00"))
        self.assertEqual(pbm410.stock_diff, Decimal("-3"))
        self.assertFalse(pbm410.available_for_publish)

        # Без изменений
        self.assertEqual([item.sku for item in result.unchanged_items], ["PBM-700"])

        # Конфликтующий дубль PBM-310 не попал в обновления
        self.assertEqual([c.sku for c in result.conflicts], ["PBM-310"])
        self.assertEqual([i.line_no for i in result.conflicts[0].items], [3, 4])

        # Ошибки: пустая цена (PBM-520) и нулевая упаковка (PBM-820)
        errors_by_sku = {err.sku: err for err in result.errors}
        self.assertEqual(set(errors_by_sku.keys()), {"PBM-520", "PBM-820"})
        self.assertEqual(errors_by_sku["PBM-520"].line_no, 6)
        self.assertEqual(errors_by_sku["PBM-820"].line_no, 9)

        # Все артикулы каталога присутствовали в прайсе (либо в обработке, либо в ошибках/конфликтах)
        self.assertEqual(result.missing_in_price, [])

    def test_headers_bom_comma_and_missing_in_price(self) -> None:
        catalog_with_header = "\ufeffартикул,цена,остаток\nPBM-900,500,5\nPBM-901,1000,1\n"
        price_with_header = "артикул,название,цена упаковки,штук в упаковке,остаток упаковок\n pbm-900 ,Болт,\"100,50\",2,0\n"

        result = self._run_on_strings(catalog_with_header, price_with_header)
        report = format_report(result)

        self.assertEqual(len(result.updated_items), 1)
        self.assertEqual(result.updated_items[0].new_price, Decimal("50.25"))
        self.assertFalse(result.updated_items[0].available_for_publish)
        self.assertEqual([i.sku for i in result.missing_in_price], ["PBM-901"])
        self.assertIn("PBM-901", report)

    def test_mixed_valid_and_broken_row_for_same_sku_goes_to_conflict(self) -> None:
        catalog = "PBM-100;500;2\n"
        price = "PBM-100;Шайба;600;1;4\nPBM-100;Шайба;;1;4\n"

        result = self._run_on_strings(catalog, price)
        self.assertEqual(result.updated_items, [])
        self.assertEqual([c.sku for c in result.conflicts], ["PBM-100"])
        self.assertEqual([e.sku for e in result.errors], ["PBM-100"])

    def test_cp1251_encoding_and_multiline_quoted_cells(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cat_path = tmp_dir / "catalog.csv"
            price_path = tmp_dir / "price.csv"

            cat_path.write_bytes("PBM-100;500;2\n".encode("cp1251"))
            price_text = 'PBM-100;"Цепь\nусиленная";650;1;5\n\nPBM-200;Трос;;1;2\n'
            price_path.write_bytes(price_text.encode("cp1251"))

            result = compare_catalog_and_price(cat_path, price_path)

        self.assertEqual(len(result.updated_items), 1)
        self.assertEqual(result.updated_items[0].name, "Цепь усиленная")
        self.assertEqual(result.updated_items[0].source_lines, [1])
        self.assertEqual(len(result.errors), 1)
        self.assertEqual(result.errors[0].sku, "PBM-200")
        self.assertEqual(result.errors[0].line_no, 4)


if __name__ == "__main__":
    unittest.main()

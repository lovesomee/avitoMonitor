import sqlite3
import pandas as pd
from io import BytesIO
from datetime import datetime

from config import DB_PATH


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS listings (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            title       TEXT,
            price_text  TEXT,
            price_num   INTEGER,
            city        TEXT,
            date_text   TEXT,
            city_filter TEXT,
            url         TEXT UNIQUE,
            scraped_at  TEXT,
            run_id      TEXT
        )
    """)
    conn.commit()
    conn.close()


def save_results(results: list[dict], run_id: str) -> int:
    if not results:
        return 0
    conn = sqlite3.connect(DB_PATH)
    saved = 0
    for r in results:
        try:
            conn.execute(
                """INSERT OR IGNORE INTO listings
                   (title, price_text, price_num, city, date_text, city_filter, url, scraped_at, run_id)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    r.get("title"), r.get("price_text"), r.get("price_num"),
                    r.get("city"), r.get("date_text"), r.get("city_filter"),
                    r.get("url"), r.get("scraped_at"), run_id,
                ),
            )
            if conn.execute("SELECT changes()").fetchone()[0]:
                saved += 1
        except Exception:
            pass
    conn.commit()
    conn.close()
    return saved


def load_history() -> pd.DataFrame:
    try:
        conn = sqlite3.connect(DB_PATH)
        df = pd.read_sql(
            "SELECT id, title, price_text, price_num, city, city_filter, date_text, url, scraped_at, run_id "
            "FROM listings ORDER BY scraped_at DESC",
            conn,
        )
        conn.close()
        return df
    except Exception:
        return pd.DataFrame()


def df_to_excel_bytes(df: pd.DataFrame) -> bytes:
    buf = BytesIO()
    df.to_excel(buf, index=False, engine="openpyxl")
    return buf.getvalue()


def pricelist_to_excel_bytes(pl_data: list[dict]) -> bytes:
    """
    Single-sheet Excel export:
      Sheet "Сводка" — one row per product, top-2 prices per city, clickable links.
    """
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill, Alignment
    from openpyxl.utils import get_column_letter

    wb = Workbook()

    # ── Shared styles ─────────────────────────────────────────────────────────
    HDR_FILL  = PatternFill("solid", fgColor="1F4E79")
    HDR_FONT  = Font(bold=True, color="FFFFFF", size=11)
    LINK_FONT = Font(color="0563C1", underline="single")
    ALT_FILL  = PatternFill("solid", fgColor="EEF4FB")
    GRAY_FILL = PatternFill("solid", fgColor="F2F2F2")
    CENTER    = Alignment(horizontal="center", vertical="center")
    VCENTER   = Alignment(vertical="center")
    WRAP      = Alignment(vertical="center", wrap_text=True)

    HDR_ALIGN = Alignment(horizontal="center", vertical="center", wrap_text=True)

    def _header(ws, headers, widths):
        ws.append(headers)
        for cell in ws[1]:
            cell.font = HDR_FONT
            cell.fill = HDR_FILL
            cell.alignment = HDR_ALIGN
        ws.row_dimensions[1].height = 36
        for i, w in enumerate(widths, 1):
            ws.column_dimensions[get_column_letter(i)].width = w
        ws.freeze_panes = "A2"

    def _link(cell, url):
        if url:
            cell.value = "Открыть"
            cell.hyperlink = url
            cell.font = LINK_FONT
        else:
            cell.value = "—"
        cell.alignment = CENTER

    def _fill_row(ws, row, ncols, fill):
        if fill:
            for c in range(1, ncols + 1):
                ws.cell(row, c).fill = fill

    def _get_nth(items, n):
        valid = [x for x in items if not x.get("is_outlier")]
        src = valid if valid else items
        return src[n - 1] if len(src) >= n else None

    def _price_text(item):
        if not item:
            return "—"
        p = item.get("price_text", "—")
        return ("⚠ " + p) if item.get("is_outlier") else p

    # ══════════════════════════════════════════════════════════════════════════
    # Sheet 1 — Сводка (2 цены на город)
    # ══════════════════════════════════════════════════════════════════════════
    ws1 = wb.active
    ws1.title = "Сводка"
    _header(ws1,
        ["№", "Товар", "Цена (Мск)", "Магазин (Мск)", "Ссылка (Мск)",
         "Цена (Рос)", "Магазин (Рос)", "Ссылка (Рос)"],
        [5, 44, 15, 28, 15, 15, 28, 15],
    )

    NCOLS = 8
    for idx, entry in enumerate(pl_data):
        cr = entry["city_results"]
        m1 = _get_nth(cr.get("Москва", []),     1)
        m2 = _get_nth(cr.get("Москва", []),     2)
        r1 = _get_nth(cr.get("Вся Россия", []), 1)
        r2 = _get_nth(cr.get("Вся Россия", []), 2)

        row_a = ws1.max_row + 1
        row_b = row_a + 1

        fill = ALT_FILL if idx % 2 else None
        if not m1 and not r1:
            fill = GRAY_FILL

        for r in (row_a, row_b):
            _fill_row(ws1, r, NCOLS, fill)
            ws1.row_dimensions[r].height = 18

        # № и Товар — объединяем на 2 строки
        ws1.cell(row_a, 1, idx + 1).alignment = CENTER
        ws1.cell(row_a, 2, entry["product"]).alignment = WRAP
        ws1.merge_cells(start_row=row_a, start_column=1, end_row=row_b, end_column=1)
        ws1.merge_cells(start_row=row_a, start_column=2, end_row=row_b, end_column=2)

        # Строка 1 — минимальная цена
        ws1.cell(row_a, 3, _price_text(m1)).alignment = CENTER
        ws1.cell(row_a, 4, (m1.get("shop") or "—") if m1 else "—").alignment = VCENTER
        _link(ws1.cell(row_a, 5), m1["url"] if m1 else "")
        ws1.cell(row_a, 6, _price_text(r1)).alignment = CENTER
        ws1.cell(row_a, 7, (r1.get("shop") or "—") if r1 else "—").alignment = VCENTER
        _link(ws1.cell(row_a, 8), r1["url"] if r1 else "")

        # Строка 2 — вторая цена
        ws1.cell(row_b, 3, _price_text(m2)).alignment = CENTER
        ws1.cell(row_b, 4, (m2.get("shop") or "—") if m2 else "—").alignment = VCENTER
        _link(ws1.cell(row_b, 5), m2["url"] if m2 else "")
        ws1.cell(row_b, 6, _price_text(r2)).alignment = CENTER
        ws1.cell(row_b, 7, (r2.get("shop") or "—") if r2 else "—").alignment = VCENTER
        _link(ws1.cell(row_b, 8), r2["url"] if r2 else "")

    ws1.auto_filter.ref = ws1.dimensions

    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()

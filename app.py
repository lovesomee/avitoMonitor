import io
import threading
import queue as _queue
from datetime import datetime

import openpyxl
import streamlit as st

from config import CITY_OPTIONS
from scraper import search_all_products
from storage import pricelist_to_excel_bytes

st.set_page_config(page_title="Avito Monitor", page_icon="🔍", layout="wide")

for key, default in [("pl_data", []), ("pl_logs", [])]:
    if key not in st.session_state:
        st.session_state[key] = default

st.title("🔍 Avito Monitor")
st.caption("Поиск минимальных цен по прайс-листу")


def _make_worker(gen_fn, result_queue):
    def worker():
        import asyncio
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
        asyncio.set_event_loop(asyncio.ProactorEventLoop())
        try:
            for update in gen_fn():
                result_queue.put(update)
        except Exception:
            import traceback
            result_queue.put({"type": "error", "message": traceback.format_exc()})
        finally:
            result_queue.put(None)
    return worker


def parse_products_from_excel(file_bytes: bytes) -> list[str]:
    wb = openpyxl.load_workbook(io.BytesIO(file_bytes))
    ws = wb.active
    products = []
    for row in ws.iter_rows(min_row=1, values_only=True):
        if len(row) < 2:
            continue
        num, name = row[0], row[1]
        if isinstance(num, int) and name and str(name).strip():
            products.append(str(name).strip())
    return products


uploaded = st.file_uploader("Загрузите прайс-лист (.xlsx)", type=["xlsx"])

products: list[str] = []
if uploaded:
    try:
        products = parse_products_from_excel(uploaded.getvalue())
    except Exception as e:
        st.error(f"Ошибка чтения файла: {e}")

if products:
    st.success(f"Найдено товаров: **{len(products)}**")
    with st.expander("Список товаров", expanded=False):
        for i, p in enumerate(products, 1):
            st.text(f"{i}. {p}")

    st.divider()

    get_shops = st.checkbox(
        "Получать название магазина (открывает объявление с мин. ценой, ~+5 сек/товар)",
        value=True,
    )
    pl_cities = {"Москва": CITY_OPTIONS["Москва"], "Вся Россия": CITY_OPTIONS["Вся Россия"]}

    est_sec = len(products) * (5 + (10 if get_shops else 0))
    st.caption(f"Примерное время: ~{est_sec // 60} мин {est_sec % 60} сек (города ищутся параллельно)")

    if st.button("▶ Запустить поиск", type="primary"):
        st.session_state.pl_data = []
        st.session_state.pl_logs = []

        progress_bar = st.progress(0, text="Инициализация...")
        log_box = st.empty()
        status_box = st.empty()

        pl_logs: list[str] = []
        pl_data: list[dict] = []

        pl_queue: _queue.Queue = _queue.Queue()
        gen = lambda: search_all_products(products, pl_cities, get_shops=get_shops, top_n=5)  # noqa: E731
        threading.Thread(target=_make_worker(gen, pl_queue), daemon=True).start()

        while True:
            try:
                update = pl_queue.get(timeout=600)
            except _queue.Empty:
                st.warning("Таймаут (10 мин).")
                break
            if update is None:
                break

            t = update["type"]
            if t == "log":
                pl_logs.append(update["message"])
                log_box.code("\n".join(pl_logs[-40:]), language=None)
            elif t == "progress":
                progress_bar.progress(min(update["value"], 1.0), text=f"{int(update['value'] * 100)}%")
            elif t == "product_done":
                pl_data.append({"product": update["product"], "city_results": update["city_results"]})
                status_box.info(f"Обработано товаров: {len(pl_data)} / {len(products)}")
            elif t == "captcha":
                st.warning("⚠ Обнаружена капча. Попробуйте позже.")
            elif t == "error":
                st.error(update["message"])

        progress_bar.progress(1.0, text="Готово!")
        st.session_state.pl_data = pl_data
        st.session_state.pl_logs = pl_logs
        st.success(f"✅ Готово. Обработано товаров: {len(pl_data)}")

    elif st.session_state.pl_logs:
        st.subheader("Лог последнего запуска")
        st.code("\n".join(st.session_state.pl_logs), language=None)

if st.session_state.pl_data:
    st.divider()

    pl_excel = pricelist_to_excel_bytes(st.session_state.pl_data)
    st.download_button(
        label="⬇ Скачать Excel",
        data=pl_excel,
        file_name=f"avito_pricelist_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx",
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )

    st.divider()

    def _get_nth(items, n):
        valid = [x for x in items if not x.get("is_outlier")]
        src = valid if valid else items
        return src[n - 1] if len(src) >= n else None

    def _fmt_price(item):
        if not item:
            return "—"
        p = item.get("price_text", "—")
        return ("⚠ " + p) if item.get("is_outlier") else p

    import pandas as pd
    rows = []
    for entry in st.session_state.pl_data:
        cr = entry["city_results"]
        msk = cr.get("Москва", [])
        ru  = cr.get("Вся Россия", [])
        m1, m2 = _get_nth(msk, 1), _get_nth(msk, 2)
        r1, r2 = _get_nth(ru,  1), _get_nth(ru,  2)
        rows.append({
            "Товар":        entry["product"],
            "Цена Мск":     _fmt_price(m1),
            "Продавец Мск": (m1.get("shop") or "—") if m1 else "—",
            "Ссылка Мск":   m1.get("url", "") if m1 else "",
            "Цена Рос":     _fmt_price(r1),
            "Продавец Рос": (r1.get("shop") or "—") if r1 else "—",
            "Ссылка Рос":   r1.get("url", "") if r1 else "",
        })
        rows.append({
            "Товар":        "",
            "Цена Мск":     _fmt_price(m2),
            "Продавец Мск": (m2.get("shop") or "—") if m2 else "—",
            "Ссылка Мск":   m2.get("url", "") if m2 else "",
            "Цена Рос":     _fmt_price(r2),
            "Продавец Рос": (r2.get("shop") or "—") if r2 else "—",
            "Ссылка Рос":   r2.get("url", "") if r2 else "",
        })

    st.dataframe(
        pd.DataFrame(rows),
        use_container_width=True,
        hide_index=True,
        column_config={
            "Товар":      st.column_config.TextColumn("Товар", width="large"),
            "Ссылка Мск": st.column_config.LinkColumn("🔗 Мск", display_text="Открыть"),
            "Ссылка Рос": st.column_config.LinkColumn("🔗 Рос", display_text="Открыть"),
        },
    )

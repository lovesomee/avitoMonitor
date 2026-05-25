import time
import random
import re
import json
from datetime import datetime
from urllib.parse import quote

from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeout

from config import SELECTORS, HEADLESS, ITEMS_PER_PAGE, SEARCH_CATEGORY

try:
    from playwright_stealth import Stealth
    _stealth = Stealth()
    STEALTH_AVAILABLE = True
except ImportError:
    STEALTH_AVAILABLE = False

# Avito intercepts JSON from internal API calls — more reliable than HTML parsing.
# We listen to responses from these URL fragments and extract item data if found.
# If the API format changes, check _api_items_from_response() below.
_API_URL_FRAGMENTS = ["api/5/items", "avito.ru/api", "/graphql"]


def _api_items_from_response(response) -> list[dict]:
    """
    Try to extract listing items from an intercepted Avito API response.
    Returns list of raw item dicts, or [] if not applicable.
    Avito's internal API format can change — update paths here if needed.
    """
    try:
        if not any(frag in response.url for frag in _API_URL_FRAGMENTS):
            return []
        data = response.json()
        # Try known paths where Avito puts item arrays
        for path in [["items"], ["result", "items"], ["data", "items"]]:
            node = data
            for key in path:
                node = node.get(key) if isinstance(node, dict) else None
                if node is None:
                    break
            if isinstance(node, list):
                return node
    except Exception:
        pass
    return []


def _normalize_api_item(raw: dict, city_name: str) -> dict | None:
    """Convert a raw Avito API item dict into our standard format."""
    try:
        price_val = raw.get("price", raw.get("priceDetailed", {}).get("value", ""))
        price_text = str(price_val) if price_val else ""
        price_num, _ = _parse_price(price_text)
        title = raw.get("title", raw.get("name", ""))
        url = raw.get("url", raw.get("urlPath", ""))
        if url and not url.startswith("http"):
            url = f"https://www.avito.ru{url}"
        location = raw.get("location", {})
        city_text = location.get("name", "") if isinstance(location, dict) else str(location)
        return {
            "title": title,
            "price_text": price_text,
            "price_num": price_num,
            "city": city_text,
            "date_text": raw.get("sortTimeStamp", raw.get("time", "")),
            "city_filter": city_name,
            "url": url,
            "scraped_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
    except Exception:
        return None


def _parse_price(text: str):
    """Returns (numeric_price, raw_text). Non-numeric prices return None for numeric."""
    if not text:
        return None, ""
    cleaned = re.sub(r"[^\d]", "", text)
    return (int(cleaned) if cleaned else None), text.strip()


def _is_relevant(product_name: str, listing_title: str) -> bool:
    """
    True if listing title contains the model code from product_name.

    Model codes are extracted from single tokens AND 2-3 adjacent tokens joined,
    because product names often split model codes with spaces ("Mah 50 R" → "mah50r")
    while listings write them without spaces ("Mah50R" → single token "mah50r").

    Matching: title token must START WITH the code, and the trailing suffix
    must contain at most 1 letter (variant like "r"/"l") or only digits (version).
      "h50"  → "h50r"   ✓   "h50r" → "h50rlr" ✗   "h35r" → "fh35r" ✗
    """
    p = product_name.lower()
    t = listing_title.lower()
    p_tokens = re.findall(r'[a-z\d]+', p)
    t_tokens  = re.findall(r'[a-z\d]+', t)

    # Candidates: single tokens + pairs + triples of consecutive tokens joined
    candidates: list[str] = list(p_tokens)
    for n in (2, 3):
        for i in range(len(p_tokens) - n + 1):
            candidates.append(''.join(p_tokens[i:i + n]))

    def _is_code(w: str) -> bool:
        return bool(re.search(r'[a-z]', w) and re.search(r'\d', w) and len(w) >= 3)

    # Prefer single-token codes; only fall back to n-grams when none found.
    # This prevents "rico2" (pair of "rico"+"2") from matching any Rico2 product
    # regardless of the model suffix.
    codes = [w for w in p_tokens if _is_code(w)]
    if not codes:
        for n in (2, 3):
            for i in range(len(p_tokens) - n + 1):
                combined = ''.join(p_tokens[i:i + n])
                if _is_code(combined):
                    codes.append(combined)

    if codes:
        def _match(code: str, token: str) -> bool:
            if not token.startswith(code):
                return False
            suffix = token[len(code):]
            if not suffix:
                return True  # exact match
            # Code ends with letter (specific variant, e.g. h50r, s75r):
            #   only allow digit-only suffix (version number like "2")
            #   "h50r" + "l" → h50rl is a different model ✗
            if code[-1].isalpha():
                return suffix.isdigit()
            # Code ends with digit (base model, e.g. h50, h35):
            #   allow single letter (variant like r/l) or digits (version)
            return len(suffix) <= 1 or suffix.isdigit()

        # Also join consecutive listing tokens to handle "H50 R" → "h50r" in titles
        t_expanded = list(t_tokens)
        for n in (2, 3):
            for i in range(len(t_tokens) - n + 1):
                t_expanded.append(''.join(t_tokens[i:i + n]))

        return any(_match(c, tt) for c in codes for tt in t_expanded)

    # Fallback: brand-only (first purely alphabetic word >= 4 chars)
    brands = [w for w in p_tokens if w.isalpha() and len(w) >= 4][:1]
    return bool(brands and brands[0] in t)


def _mark_outliers(items: list[dict]) -> list[dict]:
    """Mark items where price < 50% of the next-lowest price as suspicious outliers."""
    priced = [x for x in items if x.get("price_num")]
    priced.sort(key=lambda x: x["price_num"])
    for i, item in enumerate(priced):
        nxt = priced[i + 1]["price_num"] if i + 1 < len(priced) else None
        item["is_outlier"] = bool(nxt and item["price_num"] < nxt * 0.5)
    for item in items:
        item.setdefault("is_outlier", False)
    return items


def _parse_item(item_el, city_name: str) -> dict | None:
    try:
        title_el = item_el.query_selector(SELECTORS["title"])
        price_el = item_el.query_selector(SELECTORS["price"])
        location_el = item_el.query_selector(SELECTORS["location"])

        if not title_el:
            return None

        title = title_el.inner_text().strip()
        href = title_el.get_attribute("href") or ""
        price_raw = price_el.inner_text().strip() if price_el else ""
        location_raw = location_el.inner_text().strip() if location_el else ""

        price_num, price_text = _parse_price(price_raw)

        # Avito sometimes puts "Город · Дата" in one element — split on bullet
        parts = [p.strip() for p in location_raw.split("·")]
        city_text = parts[0] if parts else location_raw
        date_text = parts[1] if len(parts) > 1 else ""

        return {
            "title": title,
            "price_text": price_text,
            "price_num": price_num,
            "city": city_text,
            "date_text": date_text,
            "city_filter": city_name,
            "url": f"https://www.avito.ru{href}" if href.startswith("/") else href,
            "scraped_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
    except Exception:
        return None


def run_scraping(query: str, city_slugs: dict, max_pages: int, delay_min: float, delay_max: float):
    """
    Generator yielding dicts:
      {"type": "log",      "message": str}
      {"type": "progress", "value": float 0..1}
      {"type": "result",   "data": list[dict]}
      {"type": "error",    "message": str}
      {"type": "captcha"}
    """
    encoded_query = quote(query)
    total_steps = len(city_slugs) * max_pages
    step = 0

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=HEADLESS,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1366, "height": 768},
            locale="ru-RU",
            timezone_id="Europe/Moscow",
        )
        # Hide webdriver flag via JS
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )
        page = context.new_page()

        if STEALTH_AVAILABLE:
            _stealth.apply_stealth_sync(page)

        # Collect API responses intercepted during page load
        _intercepted: list[dict] = []

        def _on_response(response):
            items = _api_items_from_response(response)
            _intercepted.extend(items)

        page.on("response", _on_response)

        for city_name, city_slug in city_slugs.items():
            for page_num in range(1, max_pages + 1):
                url = f"https://www.avito.ru/{city_slug}?q={encoded_query}&p={page_num}&items_per_page={ITEMS_PER_PAGE}"
                yield {"type": "log", "message": f"🔍 {city_name} — страница {page_num}/{max_pages}"}

                try:
                    page.goto(url, wait_until="domcontentloaded", timeout=30_000)
                    # Wait longer to allow API responses to arrive before we check _intercepted
                    time.sleep(random.uniform(2.5, 3.5))
                    # Scroll a bit to mimic human
                    page.mouse.wheel(0, random.randint(200, 500))
                    time.sleep(random.uniform(0.5, 1.0))
                except PlaywrightTimeout:
                    yield {"type": "log", "message": f"⚠ Таймаут на {city_name} стр.{page_num}, пропускаем"}
                    step += 1
                    yield {"type": "progress", "value": step / total_steps}
                    continue

                # Diagnostic: log actual URL (detects redirects) and page title
                actual_url = page.url
                if actual_url != url:
                    yield {"type": "log", "message": f"↪ Редирект: {actual_url}"}
                yield {"type": "log", "message": f"📄 Заголовок страницы: {page.title()}"}
                yield {"type": "log", "message": f"🔗 API-перехвачено на этой странице: {len(_intercepted)} объектов"}

                # Captcha detection
                page_text = page.inner_text("body") if page.query_selector("body") else ""
                if any(phrase in page_text for phrase in [
                    "Подтвердите, что вы не робот",
                    "Доступ ограничен",
                    "captcha",
                ]):
                    yield {"type": "captcha"}
                    yield {"type": "log", "message": f"🚫 Обнаружена капча на {city_name} стр.{page_num}. Остановка."}
                    break

                # No results — check that the element is visible to avoid false positives
                no_results_el = page.query_selector(SELECTORS["no_results"])
                if no_results_el and no_results_el.is_visible():
                    yield {"type": "log", "message": f"ℹ Нет объявлений по запросу на {city_name} (селектор no-results)"}
                    step += 1
                    yield {"type": "progress", "value": step / total_steps}
                    break
                elif no_results_el:
                    yield {"type": "log", "message": f"⚠ Селектор no-results найден, но скрыт — игнорируем"}

                # Prefer API-intercepted data (more reliable), fall back to HTML
                if _intercepted:
                    parsed = [r for raw in _intercepted if (r := _normalize_api_item(raw, city_name))]
                    _intercepted.clear()
                    yield {"type": "log", "message": f"✅ {city_name} стр.{page_num}: {len(parsed)} объявлений (API)"}
                else:
                    items_els = page.query_selector_all(SELECTORS["item"])
                    yield {"type": "log", "message": f"🔎 HTML-режим: найдено элементов [{SELECTORS['item']}]: {len(items_els)}"}
                    if not items_els:
                        # Log a snippet of the page to help diagnose selector issues
                        snippet = page_text[:300].replace("\n", " ") if page_text else "(пусто)"
                        yield {"type": "log", "message": f"📝 Начало текста страницы: {snippet}"}
                        yield {"type": "log", "message": f"⚠ Объявления не найдены на стр.{page_num} — возможно, последняя страница или изменились селекторы"}
                        step += 1
                        yield {"type": "progress", "value": step / total_steps}
                        break
                    parsed = [r for el in items_els if (r := _parse_item(el, city_name))]
                    yield {"type": "log", "message": f"✅ {city_name} стр.{page_num}: {len(parsed)} объявлений (HTML)"}

                step += 1
                yield {"type": "progress", "value": step / total_steps}
                yield {"type": "result", "data": parsed}

                if page_num < max_pages:
                    delay = random.uniform(delay_min, delay_max)
                    yield {"type": "log", "message": f"⏳ Пауза {delay:.1f} сек..."}
                    time.sleep(delay)

        browser.close()


# ── Price-list search ──────────────────────────────────────────────────────────

def _get_shop_name(page, url: str) -> str:
    """Visit a listing page and return the seller/shop name."""
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=20_000)
        time.sleep(1.0)
        for selector in [
            '[data-marker="seller-info/name"]',
            '[data-marker="seller-info"] [data-marker*="name"]',
            '[data-marker="seller-info"] strong',
            '[data-marker="seller-info"] span',
        ]:
            el = page.query_selector(selector)
            if el:
                text = el.inner_text().strip()
                if text:
                    return text
    except Exception:
        pass
    return "—"


def _search_one_city(
    page, product: str, city_name: str, city_slug: str,
    top_n: int = 10, get_shops: bool = True,
) -> tuple[list[dict], list[str]]:
    """Search one city for one product. Returns (top_n_items, log_messages)."""
    logs: list[str] = []
    encoded = quote(product)
    cat = f"/{SEARCH_CATEGORY}" if SEARCH_CATEGORY else ""
    url = (
        f"https://www.avito.ru/{city_slug}{cat}"
        f"?q={encoded}&p=1&items_per_page={ITEMS_PER_PAGE}&sort=price&sortDirection=asc"
    )

    _intercepted: list[dict] = []

    def _on_resp(response):
        _intercepted.extend(_api_items_from_response(response))

    page.on("response", _on_resp)
    try:
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=30_000)
            time.sleep(random.uniform(1.5, 2.5))
            page.mouse.wheel(0, random.randint(100, 300))
            time.sleep(0.5)
        except PlaywrightTimeout:
            logs.append(f"  ⚠ Таймаут {city_name}")
            return [], logs

        page_text = page.inner_text("body") if page.query_selector("body") else ""
        if any(ph in page_text for ph in ["Подтвердите, что вы не робот", "Доступ ограничен", "captcha"]):
            return [{"__captcha__": True}], [f"  🚫 Капча на {city_name}"]

        no_res = page.query_selector(SELECTORS["no_results"])
        if no_res and no_res.is_visible():
            logs.append(f"  ℹ {city_name}: нет объявлений")
            return [], logs

        if _intercepted:
            raw = [r for item in list(_intercepted) if (r := _normalize_api_item(item, city_name))]
            logs.append(f"  API {city_name}: {len(raw)} объявлений")
        else:
            els = page.query_selector_all(SELECTORS["item"])
            raw = [r for el in els if (r := _parse_item(el, city_name))]
            logs.append(f"  HTML {city_name}: {len(raw)} объявлений")

    finally:
        try:
            page.remove_listener("response", _on_resp)
        except Exception:
            pass

    relevant = [x for x in raw if _is_relevant(product, x.get("title", ""))]
    logs.append(f"  ✅ {city_name}: {len(relevant)} релевантных из {len(raw)}")

    priced = [x for x in relevant if x.get("price_num")]
    priced.sort(key=lambda x: x["price_num"])
    _mark_outliers(priced)

    non_outliers = [x for x in priced if not x.get("is_outlier")]
    top2 = non_outliers[:2] if non_outliers else priced[:1]

    for item in top2:
        if get_shops and item.get("url"):
            item["shop"] = _get_shop_name(page, item["url"])
            logs.append(f"  🏪 {city_name}: {item['shop']} @ {item['price_text']}")
        else:
            item["shop"] = "—"

    for item in priced:
        item.setdefault("shop", "")

    return priced[:top_n], logs


def _city_worker(city_name: str, city_slug: str, work_q, result_q, get_shops: bool):
    """Runs in its own thread with a dedicated Playwright browser."""
    import asyncio
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())
    asyncio.set_event_loop(asyncio.ProactorEventLoop())

    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            headless=HEADLESS,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--no-sandbox",
                "--disable-dev-shm-usage",
            ],
        )
        context = browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1366, "height": 768},
            locale="ru-RU",
            timezone_id="Europe/Moscow",
        )
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined})"
        )
        page = context.new_page()
        if STEALTH_AVAILABLE:
            _stealth.apply_stealth_sync(page)

        while True:
            task = work_q.get()
            if task is None:
                break
            product, top_n = task
            try:
                items, logs = _search_one_city(page, product, city_name, city_slug, top_n, get_shops)
            except Exception as exc:
                items, logs = [], [f"  ❌ {city_name}: {exc}"]
            result_q.put((items, logs))

        browser.close()


def search_all_products(products: list[str], city_slugs: dict, get_shops: bool = True, top_n: int = 10):
    """
    Generator. Searches all products in parallel (one Playwright browser per city).

    Yields:
      {"type": "log",          "message": str}
      {"type": "progress",     "value": float 0..1}
      {"type": "captcha"}
      {"type": "product_done", "product": str,
                               "city_results": {city_name: list[item_dict]}}
        item_dict keys: title, price_text, price_num, url, city_filter, is_outlier, shop
        Only the market-minimum (first non-outlier) item has shop populated; rest have shop="".
    """
    import queue as _q
    import threading as _t

    city_list = list(city_slugs.items())
    work_qs = {cn: _q.Queue() for cn, _ in city_list}
    result_qs = {cn: _q.Queue() for cn, _ in city_list}

    workers = []
    for city_name, city_slug in city_list:
        t = _t.Thread(
            target=_city_worker,
            args=(city_name, city_slug, work_qs[city_name], result_qs[city_name], get_shops),
            daemon=True,
        )
        t.start()
        workers.append(t)

    total = len(products) * len(city_list)
    step = 0

    try:
        for idx, product in enumerate(products):
            yield {"type": "log", "message": f"🔍 [{idx + 1}/{len(products)}] {product}"}

            for city_name, _ in city_list:
                work_qs[city_name].put((product, top_n))

            city_results: dict[str, list] = {}
            all_logs: list[str] = []
            captcha = False

            for city_name, _ in city_list:
                items, logs = result_qs[city_name].get(timeout=180)
                step += 1
                all_logs.extend(logs)
                if items and isinstance(items[0], dict) and items[0].get("__captcha__"):
                    captcha = True
                    city_results[city_name] = []
                else:
                    city_results[city_name] = items

            for msg in all_logs:
                yield {"type": "log", "message": msg}

            yield {"type": "progress", "value": step / total}

            if captcha:
                yield {"type": "captcha"}
                break

            yield {"type": "product_done", "product": product, "city_results": city_results}

    finally:
        for city_name, _ in city_list:
            try:
                work_qs[city_name].put(None)
            except Exception:
                pass
        for t in workers:
            t.join(timeout=30)

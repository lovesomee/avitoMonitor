CITY_OPTIONS = {
    "Москва": "moskva",
    "Вся Россия": "all",
    "Санкт-Петербург": "sankt-peterburg",
    "Екатеринбург": "ekaterinburg",
    "Новосибирск": "novosibirsk",
    "Краснодар": "krasnodar",
}

DEFAULT_CITIES = ["Москва", "Вся Россия"]
DEFAULT_MAX_PAGES = 5
DEFAULT_DELAY_MIN = 3.0
DEFAULT_DELAY_MAX = 7.0

# headless=True gets detected and blocked by Avito; False opens a visible window but works
HEADLESS = False
ITEMS_PER_PAGE = 96  # Avito supports 50 (default) or 96
SEARCH_CATEGORY = ""  # category slug for pricelist search; "" = all categories

DB_PATH = "avito_monitor.db"

# Playwright selectors — update here if Avito changes HTML structure
SELECTORS = {
    "item": '[data-marker="item"]',
    "title": '[data-marker="item-title"]',
    "price": '[data-marker="item-price"]',
    "location": '[data-marker="item-location"]',
    "no_results": '[data-marker="no-results"]',
    "category": '[data-marker="item-line"]',
    "seller_score": '[data-marker="seller-info/score"]',
    "seller_reviews": '[data-marker="seller-info/summary"]',
}

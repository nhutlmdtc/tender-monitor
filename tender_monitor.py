"""
TENDER MONITOR - Tự động quét gói thầu từ muasamcong.mof.gov.vn
Tương thích cả Windows (Edge) và Linux (Chromium - GitHub Actions)
Đọc cấu hình từ config.yaml
"""
import os
import sys
import re
import ssl
import json
import sqlite3
import platform
from datetime import datetime, timedelta
from typing import Optional

import requests
import urllib3
import yaml

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)


# ============================================================
# 🔧 LOAD CONFIG
# ============================================================

def load_config(config_path: str = "config.yaml") -> dict:
    with open(config_path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    # Set default cho cleanup nếu chưa có
    if "cleanup" not in config:
        config["cleanup"] = {
            "enabled": True,
            "delete_after_days": 7,
            "preserve_statuses": ["Đã nộp", "Đã trúng"],
        }
    return config


CONFIG = load_config()


# ============================================================
# 📚 BẢNG MÃ
# ============================================================

NOTIFY_TYPES = {
    "TBMT": "es-notify-contractor",
    "KQLCNT": "es-result-contractor",
}

BID_FORMS = {
    "DTRR": "Đấu thầu rộng rãi",
    "CHCT": "Chào hàng cạnh tranh",
    "CDT": "Chỉ định thầu",
    "DTHC": "Đấu thầu hạn chế",
    "MSTT": "Mua sắm trực tiếp",
    "TLCT": "Tự lựa chọn",
}

INVEST_FIELDS = {
    "TV": "Tư vấn",
    "HH": "Hàng hóa",
    "XL": "Xây lắp",
    "PTV": "Phi tư vấn",
    "HHXL": "Hỗn hợp",
}


# ============================================================
# 🔐 SSL ADAPTER (fix DH_KEY_TOO_SMALL của gov.vn)
# ============================================================

class LegacySSLAdapter(requests.adapters.HTTPAdapter):
    """Relaxes the TLS security level so the handshake accepts the
    small DH key muasamcong.mof.gov.vn offers. Certificate verification
    stays on since the host's certificate itself is valid."""
    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.set_ciphers("DEFAULT@SECLEVEL=1")
        kwargs["ssl_context"] = ctx
        return super().init_poolmanager(*args, **kwargs)


# ============================================================
# 🌐 SCRAPER
# ============================================================

BASE_URL = "https://muasamcong.mof.gov.vn"
SEARCH_PAGE = f"{BASE_URL}/web/guest/home-search"
API_PATH = "/o/egp-portal-contractor-selection-v2/services/smart/search"

DEFAULT_HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
    "Content-Type": "application/json",
    "Origin": BASE_URL,
    "Referer": SEARCH_PAGE,
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36"
    ),
}


def is_linux() -> bool:
    return platform.system() == "Linux"


def is_github_actions() -> bool:
    return os.getenv("GITHUB_ACTIONS") == "true"


class TenderScraper:
    def __init__(self):
        self.session = requests.Session()
        self.session.mount("https://", LegacySSLAdapter())
        self.session.headers.update(DEFAULT_HEADERS)
        self.token = os.getenv("MANUAL_TOKEN", "")
        if self.token:
            print(f"🔑 Dùng MANUAL_TOKEN từ env")

    def refresh_token(self) -> bool:
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise ImportError(
                "Cần cài playwright:\n"
                "  pip install playwright\n"
                "  playwright install chromium"
            )

        if is_linux() or is_github_actions():
            channel = None
            headless = True
            print("🐧 Linux mode - Chromium headless")
        else:
            channel = "msedge"
            headless = False
            print("🪟 Windows mode - Edge visible")

        print("🔄 Đang lấy token qua luồng Tìm kiếm nâng cao...")

        with sync_playwright() as p:
            launch_args = {
                "headless": headless,
                "args": ["--disable-blink-features=AutomationControlled",
                         "--no-sandbox",
                         "--disable-dev-shm-usage"],
            }
            if channel:
                launch_args["channel"] = channel

            browser = p.chromium.launch(**launch_args)
            ctx = browser.new_context(
                user_agent=DEFAULT_HEADERS["User-Agent"],
                viewport={"width": 1280, "height": 800},
                locale="vi-VN",
            )
            page = ctx.new_page()
            captured = {"token": None}

            def on_req(req):
                # Chỉ bắt token từ đúng request search API (tránh nhầm token khác nếu có)
                if "search" in req.url and "token=" in req.url:
                    m = re.search(r'token=([A-Za-z0-9_\-]+)', req.url)
                    if m and len(m.group(1)) > 100 and not captured["token"]:
                        captured["token"] = m.group(1)
                        print("  🎯 BẮT ĐƯỢC TOKEN!")

            page.on("request", on_req)

            try:
                page.goto(f"{BASE_URL}/web/guest/home",
                           wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(2000)

                # Đóng banner thông báo nếu có (không phải lúc nào cũng xuất hiện)
                try:
                    page.get_by_role("button", name="Đóng thông báo").click(timeout=3000)
                except Exception:
                    pass

                # Đợi khu vực tìm kiếm thực sự xuất hiện trong DOM trước khi thao tác
                try:
                    page.wait_for_selector("a:has-text('Tìm kiếm nâng cao')", timeout=20000)
                except Exception as e:
                    print(f"  ⚠️ Không thấy link 'Tìm kiếm nâng cao' sau khi đợi: {e}")

                try:
                    page.screenshot(path="debug_before_click.png", full_page=True)
                except Exception:
                    pass

                # Mở panel "Tìm kiếm nâng cao" — dùng role="link" để tránh khớp nhầm
                # các phần tử ẩn (div gợi ý tìm kiếm) cũng chứa cùng đoạn văn bản
                page.locator("a:has-text('Tìm kiếm nâng cao')").first.click(timeout=15000)
                page.wait_for_timeout(1000)

                # Chọn tỉnh theo config — dùng contains-match nên không cần biết
                # tiền tố "Tỉnh"/"Thành phố" trên UI (vd config chỉ ghi "Đồng Tháp")
                provinces = CONFIG.get("provinces", [])
                if provinces:
                    page.get_by_text("Tỉnh/ Thành phố").click()
                    for prov in provinces:
                        try:
                            page.get_by_role("option").filter(has_text=prov).first.click(timeout=3000)
                        except Exception as e:
                            print(f"  ⚠️ Không chọn được tỉnh '{prov}': {e}")

                # Tick lĩnh vực theo config (dùng lại INVEST_FIELDS đã có sẵn trong code)
                for code in CONFIG["filters"].get("fields", []):
                    label = INVEST_FIELDS.get(code, code)
                    try:
                        page.get_by_role("checkbox", name=label, exact=True).check(timeout=3000)
                    except Exception as e:
                        print(f"  ⚠️ Không tick được lĩnh vực '{label}': {e}")

                # Điền khoảng giá
                f = CONFIG["filters"]
                try:
                    page.get_by_role("spinbutton", name="Từ").fill(str(f["price_min"]))
                    page.get_by_role("spinbutton", name="Đến").fill(str(f["price_max"]))
                except Exception as e:
                    print(f"  ⚠️ Không điền được khoảng giá: {e}")

                # Tick "Trong nước" theo config
                if f.get("domestic_only"):
                    try:
                        page.get_by_role("checkbox", name="Trong nước").check(timeout=3000)
                    except Exception:
                        pass

                # Điền ô Bên mời thầu — chỉ lấy 5 từ khoá đầu để tránh input quá dài
                investor_kw = f.get("investor_keywords", [])
                if investor_kw:
                    try:
                        box = page.get_by_placeholder("Nhập tên/mã định danh của BMT")
                        box.click()
                        box.fill(", ".join(investor_kw[:5]))
                    except Exception as e:
                        print(f"  ⚠️ Không điền được ô BMT: {e}")

                # Bấm nút Tìm kiếm cuối cùng — đây là lúc token được sinh ra
                page.get_by_role("button", name="Tìm kiếm").click(timeout=10000)

                # Đợi token xuất hiện, tối đa 20 giây
                for _ in range(20):
                    if captured["token"]:
                        break
                    page.wait_for_timeout(1000)

            except Exception as e:
                print(f"  ⚠️ Lỗi trong luồng lấy token: {e}")
                try:
                    page.screenshot(path="debug_error.png", full_page=True)
                except Exception:
                    pass

            for cookie in ctx.cookies():
                self.session.cookies.set(
                    cookie["name"], cookie["value"],
                    domain=cookie.get("domain", ".muasamcong.mof.gov.vn")
                )

            browser.close()

            if captured["token"]:
                self.token = captured["token"]
                print(f"✅ Có token (length: {len(self.token)})")
                return True

            print("❌ Không bắt được token")
            return False

    def search(self, keyword="", date_from=None, date_to=None,
               page=0, page_size=50):
        if not self.token:
            ok = self.refresh_token()
            if not ok:
                raise RuntimeError("Không lấy được token sau khi thử luồng tìm kiếm nâng cao - dừng quét")

        days_back = CONFIG.get("days_back", 1)
        if date_from is None:
            date_from = datetime.now() - timedelta(days=days_back)
        if date_to is None:
            date_to = datetime.now()

        query_obj = {
            "index": "es-contractor-selection",
            "matchType": "all-1",
            "matchFields": ["notifyNo", "bidName"],
            "filters": [
                {"fieldName": "publicDate", "searchType": "range",
                 "from": date_from.strftime("%Y-%m-%dT00:00:00.000Z"),
                 "to": date_to.strftime("%Y-%m-%dT23:59:59.999Z")},
                {"fieldName": "type", "searchType": "in",
                 "fieldValues": [NOTIFY_TYPES["TBMT"]]},
                {"fieldName": "caseKHKQ", "searchType": "not_in",
                 "fieldValues": ["1"]},
            ],
        }
        if keyword:
            query_obj["keyWordNotMatch"] = keyword

        payload = [{
            "pageSize": page_size,
            "pageNumber": str(page),
            "query": [query_obj],
        }]
        url = f"{BASE_URL}{API_PATH}?token={self.token}"

        try:
            r = self.session.post(url, json=payload, timeout=30, verify=False)
            r.raise_for_status()
            return r.json()
        except requests.HTTPError as e:
            if e.response.status_code in (401, 403):
                ok = self.refresh_token()
                if not ok:
                    raise RuntimeError("Token hết hạn và không lấy lại được - dừng quét")
                r = self.session.post(url, json=payload, timeout=30, verify=False)
                r.raise_for_status()
                return r.json()
            raise

    def search_all(self, keyword="", max_pages=30):
        days_back = CONFIG.get("days_back", 1)
        date_from = datetime.now() - timedelta(days=days_back)
        date_to = datetime.now()
        page = 0
        while page < max_pages:
            try:
                result = self.search(keyword, date_from, date_to, page, 50)
            except Exception as e:
                print(f"  ❌ Lỗi trang {page}: {e}")
                break

            content = result.get("page", {}).get("content", [])
            if not content:
                break
            for item in content:
                yield self.parse_tender(item)

            if page >= result.get("page", {}).get("totalPages", 1) - 1:
                break
            page += 1

    @staticmethod
    def parse_tender(item):
        location = ""
        prov_code = ""
        prov_name = ""
        prov_names_all = []  # 🆕 toàn bộ tỉnh/thành mà gói thầu thi công, không chỉ tỉnh đầu tiên
        if item.get("locations"):
            loc = item["locations"][0]
            prov_code = loc.get("provCode", "")
            prov_name = loc.get("provName", "")
            parts = []
            if loc.get("districtName"):
                parts.append(loc["districtName"])
            if loc.get("provName"):
                parts.append(loc["provName"])
            location = ", ".join(parts)

            # 🆕 Gói thầu có thể thi công trên nhiều tỉnh/thành cùng lúc.
            # Gom hết provName trong toàn bộ locations (bỏ trùng, giữ thứ tự xuất hiện).
            seen = set()
            for loc_item in item["locations"]:
                pname = loc_item.get("provName", "")
                if pname and pname not in seen:
                    seen.add(pname)
                    prov_names_all.append(pname)

        bid_name = ""
        if item.get("bidName"):
            bid_name = item["bidName"][0] if isinstance(item["bidName"], list) else str(item["bidName"])

        bid_price = 0
        if item.get("bidPrice"):
            bid_price = item["bidPrice"][0] if isinstance(item["bidPrice"], list) else item["bidPrice"]

        invest_field_code = ""
        if item.get("investField"):
            invest_field_code = item["investField"][0] if isinstance(item["investField"], list) else str(item["investField"])

        return {
            "notify_no": item.get("notifyNoStand", ""),
            "notify_no_short": item.get("notifyNo", ""),  # Không có -00
            "notify_id": item.get("notifyId", "") or item.get("id", ""),  # UUID
            "bid_name": bid_name,
            "investor_name": item.get("investorName", ""),
            "bid_price": bid_price,
            "bid_form_code": item.get("bidForm", ""),
            "bid_form": BID_FORMS.get(item.get("bidForm", ""), item.get("bidForm", "")),
            "bid_mode": item.get("bidMode", ""),
            "invest_field_code": invest_field_code,
            "invest_field": INVEST_FIELDS.get(invest_field_code, invest_field_code),
            "location": location,
            "prov_code": prov_code,
            "prov_name": prov_name,
            "prov_names_all": prov_names_all,  # 🆕 dùng cho filter, không dùng cho hiển thị đơn lẻ
            "close_date": item.get("bidCloseDate", ""),
            "open_date": item.get("bidOpenDate", ""),
            "public_date": item.get("publicDate", ""),
            "is_domestic": item.get("isDomestic", 0),
            "is_internet": item.get("isInternet", 1),
            "plan_no": item.get("planNo", ""),
            "process_apply": item.get("processApply", "LDT"),
            "step_code": item.get("stepCode", "notify-contractor-step-1-tbmt"),
            "es_type": item.get("type", "es-notify-contractor"),
        }

    @staticmethod
    def detail_url(tender):
        """Build URL chi tiết của gói thầu (full Liferay portal URL)"""
        if isinstance(tender, str):
            # Backward compat: nếu chỉ truyền notify_no
            return f"{BASE_URL}/web/guest/home-search?keyword={tender}"

        # Build full URL với tất cả tham số cần thiết
        notify_id = tender.get("notify_id", "")
        notify_no_short = tender.get("notify_no_short", "")
        plan_no = tender.get("plan_no", "")
        process_apply = tender.get("process_apply", "LDT")
        bid_mode = tender.get("bid_mode", "1_MTHS")
        bid_form_code = tender.get("bid_form_code", "DTRR")
        is_internet = tender.get("is_internet", 1)
        es_type = tender.get("es_type", "es-notify-contractor")
        step_code = tender.get("step_code", "notify-contractor-step-1-tbmt")

        if not notify_id:
            # Fallback: search theo notify_no
            return f"{BASE_URL}/web/guest/home-search?keyword={tender.get('notify_no', '')}"

        params = (
            f"p_p_id=egpportalcontractorselectionv2_WAR_egpportalcontractorselectionv2"
            f"&p_p_lifecycle=0&p_p_state=normal&p_p_mode=view"
            f"&_egpportalcontractorselectionv2_WAR_egpportalcontractorselectionv2_render=detail-v2"
            f"&type={es_type}"
            f"&stepCode={step_code}"
            f"&id={notify_id}"
            f"&notifyId={notify_id}"
            f"&inputResultId=undefined"
            f"&bidOpenId=undefined"
            f"&techReqId=undefined"
            f"&bidPreNotifyResultId=undefined"
            f"&bidPreOpenId=undefined"
            f"&processApply={process_apply}"
            f"&bidMode={bid_mode}"
            f"&notifyNo={notify_no_short}"
            f"&planNo={plan_no}"
            f"&pno=undefined"
            f"&step=tbmt"
            f"&isInternet={is_internet}"
            f"&caseKHKQ=undefined"
            f"&bidForm={bid_form_code}"
        )
        return f"{BASE_URL}/web/guest/contractor-selection?{params}"


# ============================================================
# 🎯 FILTER (đọc từ config.yaml)
# ============================================================

def normalize_text(text: str) -> str:
    """Normalize text để so sánh: lowercase + bỏ dấu tiếng Việt."""
    if not text:
        return ""
    import unicodedata
    text = text.lower()
    # Bỏ dấu tiếng Việt
    text = unicodedata.normalize('NFD', text)
    text = ''.join(c for c in text if unicodedata.category(c) != 'Mn')
    text = text.replace('đ', 'd').replace('Đ', 'd')
    return text


def passes_filter(t):
    f = CONFIG["filters"]
    target_provinces = CONFIG.get("provinces", [])

    # Giá
    if t["bid_price"] < f["price_min"]:
        return False, f"Giá thấp ({t['bid_price']:,})"
    if t["bid_price"] > f["price_max"]:
        return False, f"Giá cao ({t['bid_price']:,})"

    # ===========================================================
    # Tỉnh - so khớp theo TÊN tỉnh (vì sau sáp nhập 2025, code có thể đổi)
    #
    # 🆕 Gói thầu có thể thi công trên NHIỀU tỉnh/thành cùng lúc.
    # Chỉ cần MỘT trong các tỉnh đó khớp target_provinces là gói được giữ
    # (OR trên toàn bộ danh sách địa điểm) — không cần thêm các tỉnh
    # ngoài địa bàn chủ lực (VD: TP.HCM) vào config.
    # ===========================================================
    if target_provinces:
        prov_match = False
        # prov_names_all: dữ liệu mới (nhiều tỉnh). Fallback prov_name đơn cho record cũ trong DB.
        prov_list = t.get("prov_names_all") or ([t["prov_name"]] if t.get("prov_name") else [])

        for prov_name in prov_list:
            prov_lower = prov_name.lower()
            for tp in target_provinces:
                tp_lower = tp.lower().replace("tỉnh ", "").replace("thành phố ", "")
                if tp_lower in prov_lower or prov_lower in tp_lower:
                    prov_match = True
                    break
            if prov_match:
                break

        if not prov_match:
            return False, f"Ngoài KV ({', '.join(prov_list) if prov_list else t.get('prov_name', '')})"

    # Lĩnh vực
    if f["fields"] and t["invest_field_code"] not in f["fields"]:
        return False, f"Sai LV ({t['invest_field']})"

    # Hình thức loại trừ
    if f["exclude_bid_forms"] and t["bid_form_code"] in f["exclude_bid_forms"]:
        return False, f"HT loại trừ ({t['bid_form']})"

    # Trong nước
    if f["domestic_only"] and not t["is_domestic"]:
        return False, "Nước ngoài"

    # Keywords trong tên gói thầu
    name_lower = t["bid_name"].lower()
    if f["keywords_must_have"]:
        if not any(kw.lower() in name_lower for kw in f["keywords_must_have"]):
            return False, "Không có TK bắt buộc"
    if f["keywords_exclude"]:
        for kw in f["keywords_exclude"]:
            if kw.lower() in name_lower:
                return False, f"Có TK loại trừ: '{kw}'"

    # ===========================================================
    # FILTER BÊN MỜI THẦU - Logic OR linh hoạt
    #
    # ① Blacklist: luôn loại trừ (AND)
    # ② Whitelist HOẶC Keyword: chỉ cần khớp 1 trong 2 (OR)
    # ===========================================================
    investor_name = t.get("investor_name", "")
    investor_normalized = normalize_text(investor_name)

    # ① BLACKLIST - Luôn loại trừ (AND)
    investors_exclude = f.get("investors_exclude") or []
    if investors_exclude:
        for blacklist_item in investors_exclude:
            if normalize_text(blacklist_item) in investor_normalized:
                return False, f"BMT bị loại trừ: '{blacklist_item}'"

    # ② WHITELIST + KEYWORD - OR logic
    investors_must_have = f.get("investors_must_have") or []
    investor_keywords = f.get("investor_keywords") or []

    # Chỉ áp dụng OR check khi có ÍT NHẤT 1 list được điền
    if investors_must_have or investor_keywords:
        match_whitelist = False
        match_keyword = False

        # Check whitelist
        if investors_must_have:
            for whitelist_item in investors_must_have:
                if normalize_text(whitelist_item) in investor_normalized:
                    match_whitelist = True
                    break

        # Check keyword
        if investor_keywords:
            for kw in investor_keywords:
                if normalize_text(kw) in investor_normalized:
                    match_keyword = True
                    break

        # OR logic: chỉ cần khớp 1 trong 2 là OK
        if not (match_whitelist or match_keyword):
            return False, f"BMT không khớp WL/keyword ({investor_name[:40]})"

    return True, "OK"


# ============================================================
# 💾 DATABASE
# ============================================================

DB_PATH = CONFIG["database"]["path"]


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS tenders (
            notify_no TEXT PRIMARY KEY,
            notify_no_short TEXT,
            notify_id TEXT,
            bid_name TEXT, investor_name TEXT, bid_price INTEGER,
            bid_form TEXT, bid_form_code TEXT, bid_mode TEXT,
            invest_field TEXT, invest_field_code TEXT,
            location TEXT, prov_code TEXT, prov_name TEXT, prov_names_all TEXT,
            close_date TEXT, open_date TEXT, public_date TEXT,
            is_domestic INTEGER, is_internet INTEGER,
            plan_no TEXT, process_apply TEXT, step_code TEXT, es_type TEXT,
            passed_filter INTEGER, filter_reason TEXT,
            crawled_at TEXT,
            first_seen_at TEXT
        )
    """)
    # Migration: thêm cột mới nếu chưa có (cho DB cũ)
    new_cols = [
        "notify_no_short TEXT", "notify_id TEXT",
        "prov_name TEXT", "prov_names_all TEXT", "open_date TEXT", "is_domestic INTEGER",
        "is_internet INTEGER",
        "bid_form_code TEXT", "invest_field_code TEXT",
        "plan_no TEXT", "process_apply TEXT", "step_code TEXT", "es_type TEXT",
        "first_seen_at TEXT"
    ]
    for col in new_cols:
        try:
            conn.execute(f"ALTER TABLE tenders ADD COLUMN {col}")
        except sqlite3.OperationalError:
            pass  # Cột đã tồn tại
    conn.commit()
    return conn


def is_seen(conn, notify_no):
    return conn.execute(
        "SELECT 1 FROM tenders WHERE notify_no=?", (notify_no,)
    ).fetchone() is not None


def save(conn, t, passed, reason):
    now = datetime.now().isoformat()
    prov_names_all_str = ",".join(t.get("prov_names_all") or ([t["prov_name"]] if t.get("prov_name") else []))
    conn.execute("""
        INSERT OR REPLACE INTO tenders
        (notify_no, notify_no_short, notify_id,
         bid_name, investor_name, bid_price, bid_form, bid_form_code,
         bid_mode, invest_field, invest_field_code, location, prov_code, prov_name, prov_names_all,
         close_date, open_date, public_date, is_domestic, is_internet,
         plan_no, process_apply, step_code, es_type,
         passed_filter, filter_reason, crawled_at, first_seen_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,
                COALESCE((SELECT first_seen_at FROM tenders WHERE notify_no=?), ?))
    """, (
        t["notify_no"], t.get("notify_no_short", ""), t.get("notify_id", ""),
        t["bid_name"], t["investor_name"], t["bid_price"],
        t["bid_form"], t["bid_form_code"], t["bid_mode"],
        t["invest_field"], t["invest_field_code"],
        t["location"], t["prov_code"], t["prov_name"], prov_names_all_str,
        t["close_date"], t["open_date"], t["public_date"],
        t["is_domestic"], t.get("is_internet", 1),
        t.get("plan_no", ""), t.get("process_apply", "LDT"),
        t.get("step_code", "notify-contractor-step-1-tbmt"),
        t.get("es_type", "es-notify-contractor"),
        1 if passed else 0, reason, now,
        t["notify_no"], now,
    ))
    conn.commit()


# ============================================================
# 📊 GOOGLE SHEET UPLOAD (4 tabs)
# ============================================================

def upload_to_gsheet(newly_discovered_notify_nos=None):
    gs_config = CONFIG["google_sheet"]
    spreadsheet_id = gs_config["spreadsheet_id"]
    sheet_name = gs_config.get("sheet_name", "Gói thầu")

    if not spreadsheet_id or "PASTE" in spreadsheet_id:
        print("⚠️ Chưa cấu hình spreadsheet_id")
        return False

    creds_file = "credentials.json"
    if not os.path.exists(creds_file):
        print(f"⚠️ Không tìm thấy {creds_file}")
        return False

    try:
        import gspread
        from google.oauth2.service_account import Credentials
    except ImportError:
        print("⚠️ Cài: pip install gspread google-auth")
        return False

    print("📤 Đang upload Google Sheet...")

    try:
        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        creds = Credentials.from_service_account_file(creds_file, scopes=scopes)
        client = gspread.authorize(creds)
        sh = client.open_by_key(spreadsheet_id)

        # Lấy data
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.execute("""
            SELECT notify_no, bid_name, investor_name, bid_price, bid_form,
                   invest_field, prov_name, close_date, public_date,
                   first_seen_at,
                   notify_no_short, notify_id, plan_no, process_apply,
                   bid_mode, bid_form_code, is_internet, es_type, step_code,
                   prov_names_all
            FROM tenders WHERE passed_filter=1
            ORDER BY public_date DESC
        """)
        rows = cursor.fetchall()
        conn.close()

        if not rows:
            print("  ℹ️ Chưa có gói nào qua filter")
            return False

        # Upload Tab 1: "Tất cả gói thầu"
        upload_main_tab(sh, sheet_name, rows)

        # Setup các tab phụ (formula tự pull data)
        setup_tracking_tab(sh, sheet_name)
        setup_deadline_tab(sh, sheet_name)

        # Setup tab "Cấu hình" (chỉ tạo nếu chưa có, không ghi đè khi user đã chỉnh)
        setup_config_tab(sh)

        # 📧 Track gói mới để Apps Script gửi email thông báo
        track_new_packages_for_email(sh, rows, newly_discovered_notify_nos)

        sheet_url = f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}"
        print(f"✅ Đã upload {len(rows)} gói")
        print(f"🔗 {sheet_url}")
        return True

    except Exception as e:
        print(f"❌ Lỗi Google Sheet: {e}")
        import traceback
        traceback.print_exc()
        return False


def track_new_packages_for_email(sh, all_rows, newly_discovered_notify_nos=None):
    """Ghi các gói mới vào Tab '📧 Email Queue' để Apps Script gửi email.

    Logic:
    - Chỉ xét các gói THỰC SỰ mới xuất hiện trong lần quét này
      (newly_discovered_notify_nos — tính từ việc DB chưa từng thấy notify_no
      đó trước khi lưu lần này). Việc 1 gói CŨ mới lần đầu đạt điều kiện lọc
      (do đổi filter, hoặc refilter lại toàn bộ DB) KHÔNG được tính là "mới"
      — tránh gửi nhầm email cho gói đã tồn tại từ trước, kể cả khi gói đó
      chưa từng có trong Email Queue.
    - Trong số các gói thực sự mới đó, bỏ qua thêm nếu đã có trong Queue
      (phòng hờ trùng lặp) hoặc đã hết hạn nộp.
    - Set sent_status = "pending" → Apps Script sẽ pick up và gửi
    """
    import gspread

    QUEUE_TAB = "📧 Email Queue"

    try:
        # Bước 1: Lấy hoặc tạo Tab Queue
        try:
            ws = sh.worksheet(QUEUE_TAB)
            existing_data = ws.get_all_values()
        except gspread.WorksheetNotFound:
            ws = sh.add_worksheet(title=QUEUE_TAB, rows=2000, cols=10)
            # Init header
            headers = [
                "notify_no", "bid_name", "investor_name", "bid_price",
                "invest_field", "prov_name", "close_date", "days_left",
                "added_at", "sent_status"
            ]
            ws.update(values=[headers], range_name='A1')
            ws.format("A1:J1", {
                "backgroundColor": {"red": 0.18, "green": 0.33, "blue": 0.59},
                "textFormat": {
                    "foregroundColor": {"red": 1, "green": 1, "blue": 1},
                    "bold": True
                }
            })
            existing_data = [headers]

        # Bước 2: Lấy set các notify_no đã có trong Queue
        existing_notify_nos = set()
        if len(existing_data) > 1:
            for row in existing_data[1:]:
                if row and row[0]:
                    existing_notify_nos.add(row[0].strip())

        # Bước 3: Tìm gói MỚI thực sự (chỉ trong newly_discovered_notify_nos)
        new_rows_for_queue = []
        today = datetime.now().date()
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        for row in all_rows:
            notify_no = row[0]

            # 🆕 Chỉ xét gói thực sự mới phát hiện trong lần quét này.
            # newly_discovered_notify_nos=None nghĩa là không giới hạn (dùng khi
            # gọi hàm này độc lập ngoài run(), không nên xảy ra trong luồng chính).
            if newly_discovered_notify_nos is not None and notify_no not in newly_discovered_notify_nos:
                continue

            if notify_no in existing_notify_nos:
                continue  # Đã có trong Queue, skip

            # Tính ngày còn lại
            close_date_str = row[7][:10] if row[7] else ""
            days_left = ""
            if close_date_str:
                try:
                    close_date_obj = datetime.strptime(close_date_str, "%Y-%m-%d").date()
                    days_left = (close_date_obj - today).days
                except Exception:
                    pass

            # 🛑 Chặn gửi email cho gói đã hết hạn nộp — dù gói này "mới" với
            # Queue (chưa từng gửi trước đây), nếu hạn nộp đã qua so với hôm
            # nay thì không còn giá trị thông báo. Trường hợp này xảy ra khi
            # gói cũ trong DB mới lần đầu đạt điều kiện lọc (đổi filter, hoặc
            # refilter lại toàn bộ DB) dù thực tế đã hết hạn từ lâu.
            if days_left != "" and days_left < 0:
                continue

            # Convert giá thành tỷ đồng cho dễ đọc
            price_b = (row[3] or 0) / 1_000_000_000
            price_str = f"{price_b:.2f} tỷ"

            new_rows_for_queue.append([
                notify_no,
                row[1] or "",      # bid_name
                row[2] or "",      # investor_name
                price_str,
                row[5] or "",      # invest_field
                row[6] or "",      # prov_name
                close_date_str,
                str(days_left) if days_left != "" else "",
                now_str,
                "pending"          # sent_status - Apps Script sẽ pick up
            ])

        # Bước 4: Append vào Tab Queue
        if new_rows_for_queue:
            # Append vào cuối Tab
            ws.append_rows(new_rows_for_queue, value_input_option='USER_ENTERED')
            print(f"  📧 Thêm {len(new_rows_for_queue)} gói mới vào Email Queue")
        else:
            print(f"  📧 Không có gói mới cần thông báo email")

        # Bước 5: Dọn dẹp - xóa các row "sent" cũ hơn 30 ngày (giữ Queue gọn)
        if len(existing_data) > 1:
            cutoff_date = today - timedelta(days=30)
            rows_to_keep = [existing_data[0]]  # Giữ header

            for row in existing_data[1:]:
                if not row or not row[0]:
                    continue
                added_at_str = row[8] if len(row) > 8 else ""
                sent_status = row[9] if len(row) > 9 else ""

                # Giữ row "pending" hoặc row "sent" trong vòng 30 ngày
                keep = True
                if sent_status == "sent" and added_at_str:
                    try:
                        added_date = datetime.strptime(added_at_str[:10], "%Y-%m-%d").date()
                        if added_date < cutoff_date:
                            keep = False
                    except Exception:
                        pass

                if keep:
                    rows_to_keep.append(row)

            # Nếu có row bị xóa, rewrite Queue
            if len(rows_to_keep) < len(existing_data):
                ws.clear()
                ws.update(values=rows_to_keep, range_name='A1', value_input_option='USER_ENTERED')
                deleted_count = len(existing_data) - len(rows_to_keep)
                print(f"  🗑️ Đã dọn {deleted_count} row Queue cũ (> 30 ngày)")

    except Exception as e:
        # Không crash workflow nếu lỗi email queue
        print(f"  ⚠️ Lỗi update Email Queue: {str(e)[:100]}")


def upload_main_tab(sh, sheet_name, rows):
    """Tab 1: Tất cả gói thầu - 16 cột chi tiết

    GIỮ LẠI các cột user edit (Trạng thái, Ghi chú, Ưu tiên, Phương thức, Quy trình)
    bằng cách đọc Sheet hiện tại TRƯỚC khi clear.
    """
    import gspread

    # ============================================================
    # 🔒 BƯỚC 1: BACKUP các cột user edit (Trạng thái, Ghi chú, ...)
    # ============================================================
    user_edits = {}  # {notify_no: {status, note, priority, method, process}}

    try:
        ws = sh.worksheet(sheet_name)
        # Đọc toàn bộ data hiện tại để backup user edits
        all_values = ws.get_all_values()

        if len(all_values) > 1:  # Có data (không chỉ header)
            for row in all_values[1:]:  # Skip header
                if not row or len(row) < 1:
                    continue
                notify_no = row[0].strip() if row[0] else ""
                if not notify_no:
                    continue

                # Backup 5 cột user edit
                user_edits[notify_no] = {
                    "status":   row[10].strip() if len(row) > 10 and row[10] else "",  # K
                    "note":     row[11].strip() if len(row) > 11 and row[11] else "",  # L
                    "priority": row[13].strip() if len(row) > 13 and row[13] else "",  # N
                    "method":   row[14].strip() if len(row) > 14 and row[14] else "",  # O
                    "process":  row[15].strip() if len(row) > 15 and row[15] else "",  # P
                }

        if user_edits:
            print(f"  💾 Backup user edits cho {len(user_edits)} gói")

        ws.clear()
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=sheet_name, rows=2000, cols=20)

    # Header (16 cột theo thiết kế)
    headers = [
        "Mã TBMT", "Tên gói thầu", "Bên mời thầu", "Giá (VNĐ)",
        "Hình thức", "Lĩnh vực", "Tỉnh", "Hạn nộp", "Ngày đăng",
        "Link", "Trạng thái", "Ghi chú", "Ngày còn lại",
        "Ưu tiên", "Phương thức", "Quy trình"
    ]

    # ============================================================
    # 🔄 BƯỚC 2: Build data, RESTORE user edits nếu có
    # ============================================================
    today_str = datetime.now().strftime("%Y-%m-%d")
    data = [headers]
    restored_count = 0

    for row in rows:
        notify_no = row[0]
        # Build tender dict từ row để pass vào detail_url
        tender_dict = {
            "notify_no": row[0],
            "notify_no_short": row[10] or "",
            "notify_id": row[11] or "",
            "plan_no": row[12] or "",
            "process_apply": row[13] or "LDT",
            "bid_mode": row[14] or "1_MTHS",
            "bid_form_code": row[15] or "DTRR",
            "is_internet": row[16] if row[16] is not None else 1,
            "es_type": row[17] or "es-notify-contractor",
            "step_code": row[18] or "notify-contractor-step-1-tbmt",
        }
        detail_link = TenderScraper.detail_url(tender_dict)
        link_formula = f'=HYPERLINK("{detail_link}";"Xem")'

        # Format hạn nộp - parse từ ISO sang Date object Python rồi tính sẵn ngày còn lại
        # Tránh phụ thuộc Google Sheet locale parse text date
        close_date_str = row[7][:10] if row[7] else ""
        public_date_str = row[8][:10] if row[8] else ""

        # Tính số ngày còn lại bằng Python (không dùng formula)
        days_left = ""
        if close_date_str:
            try:
                close_date_obj = datetime.strptime(close_date_str, "%Y-%m-%d").date()
                today = datetime.now().date()
                days_left = (close_date_obj - today).days
            except Exception:
                days_left = ""

        # 🔒 RESTORE user edits (nếu gói này đã có trên Sheet)
        prev = user_edits.get(notify_no, {})
        status   = prev.get("status")   or "Mới"   # Default "Mới" cho gói mới
        note     = prev.get("note")     or ""
        priority = prev.get("priority") or ""
        method   = prev.get("method")   or ""
        process  = prev.get("process")  or ""

        if prev:
            restored_count += 1

        # 🆕 Cột "Tỉnh" hiển thị đủ các địa bàn nếu gói thi công nhiều tỉnh (row[19] = prov_names_all)
        prov_names_all_str = row[19] if len(row) > 19 and row[19] else ""
        prov_display = prov_names_all_str.replace(",", ", ") if prov_names_all_str else (row[6] or "")

        data.append([
            row[0],            # A: Mã TBMT
            row[1],            # B: Tên
            row[2],            # C: BMT
            row[3],            # D: Giá
            row[4],            # E: Hình thức
            row[5],            # F: Lĩnh vực
            prov_display,      # G: Tỉnh (🆕 đủ tất cả địa bàn nếu đa tỉnh)
            close_date_str,    # H: Hạn nộp
            public_date_str,   # I: Ngày đăng
            link_formula,      # J: Link
            status,            # K: Trạng thái (✅ RESTORED)
            note,              # L: Ghi chú (✅ RESTORED)
            days_left,         # M: Ngày còn lại
            priority,          # N: Ưu tiên (✅ RESTORED)
            method,            # O: Phương thức (✅ RESTORED)
            process,           # P: Quy trình (✅ RESTORED)
        ])

    if restored_count > 0:
        print(f"  ✅ Khôi phục {restored_count} gói có trạng thái cũ")

    # Upload data
    ws.update(values=data, range_name='A1', value_input_option='USER_ENTERED')

    # Format header
    ws.format("A1:P1", {
        "backgroundColor": {"red": 0.18, "green": 0.33, "blue": 0.59},
        "textFormat": {
            "foregroundColor": {"red": 1, "green": 1, "blue": 1},
            "bold": True,
            "fontSize": 11
        },
        "horizontalAlignment": "CENTER",
        "verticalAlignment": "MIDDLE",
    })

    # Format cột giá
    ws.format("D2:D2000", {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}})

    # Format ngày
    ws.format("H2:I2000", {"numberFormat": {"type": "DATE", "pattern": "dd/mm/yyyy"}})

    # Freeze panes (cố định header + 2 cột đầu)
    ws.freeze(rows=1, cols=2)

    # Set column widths
    widths = [
        (0, 130),   # A: Mã TBMT
        (1, 380),   # B: Tên
        (2, 250),   # C: BMT
        (3, 130),   # D: Giá
        (4, 160),   # E: Hình thức
        (5, 90),    # F: Lĩnh vực
        (6, 180),   # G: Tỉnh (nới rộng cho gói đa tỉnh)
        (7, 100),   # H: Hạn nộp
        (8, 100),   # I: Ngày đăng
        (9, 70),    # J: Link
        (10, 130),  # K: Trạng thái
        (11, 200),  # L: Ghi chú
        (12, 90),   # M: Ngày còn lại
        (13, 90),   # N: Ưu tiên
        (14, 130),  # O: Phương thức
        (15, 100),  # P: Quy trình
    ]
    requests_batch = []
    for col_idx, width in widths:
        requests_batch.append({
            "updateDimensionProperties": {
                "range": {"sheetId": ws.id, "dimension": "COLUMNS",
                          "startIndex": col_idx, "endIndex": col_idx + 1},
                "properties": {"pixelSize": width},
                "fields": "pixelSize",
            }
        })

    # Set row height for header
    requests_batch.append({
        "updateDimensionProperties": {
            "range": {"sheetId": ws.id, "dimension": "ROWS",
                      "startIndex": 0, "endIndex": 1},
            "properties": {"pixelSize": 40},
            "fields": "pixelSize",
        }
    })

    sh.batch_update({"requests": requests_batch})

    # Data validation cho cột K (Trạng thái) - dropdown
    setup_data_validation(sh, ws, len(rows))

    # Conditional formatting
    setup_conditional_formatting(sh, ws)

    # Apply auto filter
    ws.set_basic_filter()


def setup_data_validation(sh, ws, num_rows):
    """Setup dropdown cho cột Trạng thái và Ưu tiên"""
    requests_batch = [
        # Cột K: Trạng thái
        {
            "setDataValidation": {
                "range": {
                    "sheetId": ws.id,
                    "startRowIndex": 1,
                    "endRowIndex": num_rows + 100,
                    "startColumnIndex": 10,
                    "endColumnIndex": 11,
                },
                "rule": {
                    "condition": {
                        "type": "ONE_OF_LIST",
                        "values": [
                            {"userEnteredValue": "Mới"},
                            {"userEnteredValue": "Đang xem"},
                            {"userEnteredValue": "Đang làm HSDT"},
                            {"userEnteredValue": "Đã nộp"},
                            {"userEnteredValue": "Bỏ qua"},
                            {"userEnteredValue": "Đã trúng"},
                            {"userEnteredValue": "Trượt"},
                        ]
                    },
                    "showCustomUi": True,
                    "strict": False,
                }
            }
        },
        # Cột N: Ưu tiên
        {
            "setDataValidation": {
                "range": {
                    "sheetId": ws.id,
                    "startRowIndex": 1,
                    "endRowIndex": num_rows + 100,
                    "startColumnIndex": 13,
                    "endColumnIndex": 14,
                },
                "rule": {
                    "condition": {
                        "type": "ONE_OF_LIST",
                        "values": [
                            {"userEnteredValue": "Cao"},
                            {"userEnteredValue": "Trung bình"},
                            {"userEnteredValue": "Thấp"},
                        ]
                    },
                    "showCustomUi": True,
                    "strict": False,
                }
            }
        },
    ]
    sh.batch_update({"requests": requests_batch})


def setup_conditional_formatting(sh, ws):
    """Highlight các trạng thái và deadline.

    LƯU Ý: Khi dùng Google Sheets API, CUSTOM_FORMULA KHÔNG cần dấu = ở đầu.
    Nhưng khi gõ trên UI thì PHẢI có dấu =. Đây là quirk của API.
    """
    # Xóa conditional formatting cũ trước (tránh duplicate khi chạy lại)
    try:
        sheet_metadata = sh.fetch_sheet_metadata()
        for s in sheet_metadata.get('sheets', []):
            if s['properties']['sheetId'] == ws.id:
                existing = s.get('conditionalFormats', [])
                if existing:
                    delete_requests = [{
                        "deleteConditionalFormatRule": {
                            "sheetId": ws.id,
                            "index": 0
                        }
                    } for _ in existing]
                    sh.batch_update({"requests": delete_requests})
                break
    except Exception:
        pass

    requests_batch = [
        # Hạn nộp < 3 ngày → đỏ
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [{
                        "sheetId": ws.id,
                        "startRowIndex": 1, "endRowIndex": 2000,
                        "startColumnIndex": 0, "endColumnIndex": 16,
                    }],
                    "booleanRule": {
                        "condition": {
                            "type": "CUSTOM_FORMULA",
                            "values": [{"userEnteredValue": "=AND(ISNUMBER($M2),$M2>=0,$M2<3)"}]
                        },
                        "format": {
                            "backgroundColor": {"red": 1.0, "green": 0.85, "blue": 0.85}
                        }
                    }
                },
                "index": 0
            }
        },
        # Hạn nộp 3-7 ngày → cam
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [{
                        "sheetId": ws.id,
                        "startRowIndex": 1, "endRowIndex": 2000,
                        "startColumnIndex": 0, "endColumnIndex": 16,
                    }],
                    "booleanRule": {
                        "condition": {
                            "type": "CUSTOM_FORMULA",
                            "values": [{"userEnteredValue": "=AND(ISNUMBER($M2),$M2>=3,$M2<=7)"}]
                        },
                        "format": {
                            "backgroundColor": {"red": 1.0, "green": 0.95, "blue": 0.8}
                        }
                    }
                },
                "index": 0
            }
        },
        # Quá hạn → xám + gạch ngang
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [{
                        "sheetId": ws.id,
                        "startRowIndex": 1, "endRowIndex": 2000,
                        "startColumnIndex": 0, "endColumnIndex": 16,
                    }],
                    "booleanRule": {
                        "condition": {
                            "type": "CUSTOM_FORMULA",
                            "values": [{"userEnteredValue": "=AND(ISNUMBER($M2),$M2<0)"}]
                        },
                        "format": {
                            "backgroundColor": {"red": 0.9, "green": 0.9, "blue": 0.9},
                            "textFormat": {"strikethrough": True}
                        }
                    }
                },
                "index": 0
            }
        },
        # Trạng thái = "Đã trúng" → xanh lá
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [{
                        "sheetId": ws.id,
                        "startRowIndex": 1, "endRowIndex": 2000,
                        "startColumnIndex": 0, "endColumnIndex": 16,
                    }],
                    "booleanRule": {
                        "condition": {
                            "type": "CUSTOM_FORMULA",
                            "values": [{"userEnteredValue": '=$K2="Đã trúng"'}]
                        },
                        "format": {
                            "backgroundColor": {"red": 0.85, "green": 0.95, "blue": 0.85}
                        }
                    }
                },
                "index": 0
            }
        },
        # Trạng thái "Bỏ qua" / "Trượt" → xám nhạt
        {
            "addConditionalFormatRule": {
                "rule": {
                    "ranges": [{
                        "sheetId": ws.id,
                        "startRowIndex": 1, "endRowIndex": 2000,
                        "startColumnIndex": 0, "endColumnIndex": 16,
                    }],
                    "booleanRule": {
                        "condition": {
                            "type": "CUSTOM_FORMULA",
                            "values": [{"userEnteredValue": '=OR($K2="Bỏ qua",$K2="Trượt")'}]
                        },
                        "format": {
                            "backgroundColor": {"red": 0.93, "green": 0.93, "blue": 0.93},
                            "textFormat": {"foregroundColor": {"red": 0.5, "green": 0.5, "blue": 0.5}}
                        }
                    }
                },
                "index": 0
            }
        },
    ]

    # Thử apply từng rule một, skip rule lỗi để không fail toàn bộ
    success_count = 0
    for req in requests_batch:
        try:
            sh.batch_update({"requests": [req]})
            success_count += 1
        except Exception as e:
            print(f"  ⚠️ Skip 1 conditional rule: {str(e)[:80]}")

    if success_count > 0:
        print(f"  ✅ Đã apply {success_count}/{len(requests_batch)} conditional formatting rules")


def setup_tracking_tab(sh, main_sheet_name):
    """Tab 2: Đang theo dõi - Pull data từ DB những gói có trạng thái Đang xem/Đang làm HSDT/Đã nộp.

    Lưu ý: Vì FILTER formula không hoạt động ổn định với locale tiếng Việt,
    ta đọc trực tiếp trạng thái từ Sheet "Gói thầu" rồi ghi qua Tab "Đang theo dõi".
    """
    import gspread

    tab_name = "Đang theo dõi"
    try:
        ws = sh.worksheet(tab_name)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=tab_name, rows=500, cols=20)

    ws.clear()

    # Header
    headers = [
        "Mã TBMT", "Tên gói thầu", "Bên mời thầu", "Giá (VNĐ)",
        "Hình thức", "Lĩnh vực", "Tỉnh", "Hạn nộp", "Ngày đăng",
        "Link", "Trạng thái", "Ghi chú", "Ngày còn lại",
        "Ưu tiên", "Phương thức", "Quy trình"
    ]

    # Đọc data từ tab "Gói thầu"
    try:
        main_ws = sh.worksheet(main_sheet_name)
        all_data = main_ws.get_all_values()
    except Exception as e:
        print(f"  ⚠️ Không đọc được tab '{main_sheet_name}': {e}")
        return

    # Filter: chỉ giữ dòng có cột K (index 10) là 1 trong các trạng thái cần
    tracking_statuses = ["Đang xem", "Đang làm HSDT", "Đã nộp"]
    filtered_rows = []

    if len(all_data) > 1:  # Có data (không chỉ header)
        for row in all_data[1:]:  # Skip header
            # Đảm bảo row đủ dài
            if len(row) < 11:
                continue
            status = row[10]  # Cột K
            if status in tracking_statuses:
                filtered_rows.append(row)

    # Ghi data
    if filtered_rows:
        # Pad rows về đủ 16 cột
        padded_rows = []
        for row in filtered_rows:
            padded = list(row) + [""] * (16 - len(row))
            padded_rows.append(padded[:16])
        data_to_write = [headers] + padded_rows
    else:
        data_to_write = [
            headers,
            ["(Chưa có gói thầu nào đang theo dõi - hãy đổi cột Trạng thái ở tab Gói thầu)"] + [""] * 15
        ]

    ws.update(values=data_to_write, range_name='A1', value_input_option='USER_ENTERED')

    # Format header
    ws.format("A1:P1", {
        "backgroundColor": {"red": 0.18, "green": 0.33, "blue": 0.59},
        "textFormat": {
            "foregroundColor": {"red": 1, "green": 1, "blue": 1},
            "bold": True,
        },
        "horizontalAlignment": "CENTER",
    })
    ws.format("D2:D500", {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}})
    ws.freeze(rows=1)


def setup_deadline_tab(sh, main_sheet_name):
    """Tab 3: Lịch nộp HSDT - Pull các gói đang làm/đã nộp HSDT, sort theo Hạn nộp."""
    import gspread

    tab_name = "Lịch nộp HSDT"
    try:
        ws = sh.worksheet(tab_name)
    except gspread.WorksheetNotFound:
        ws = sh.add_worksheet(title=tab_name, rows=500, cols=20)

    ws.clear()

    # Header (chỉ các cột quan trọng)
    headers = ["Mã TBMT", "Tên gói thầu", "Giá (VNĐ)", "Tỉnh",
               "Hạn nộp", "Trạng thái", "Ngày còn lại"]

    # Đọc data từ tab "Gói thầu"
    try:
        main_ws = sh.worksheet(main_sheet_name)
        all_data = main_ws.get_all_values()
    except Exception as e:
        print(f"  ⚠️ Không đọc được tab '{main_sheet_name}': {e}")
        return

    # Filter: chỉ "Đang làm HSDT" và "Đã nộp"
    target_statuses = ["Đang làm HSDT", "Đã nộp"]
    filtered_rows = []

    if len(all_data) > 1:
        for row in all_data[1:]:
            if len(row) < 13:
                continue
            status = row[10]  # K
            if status in target_statuses:
                # Lấy các cột: A(0), B(1), D(3), G(6), H(7), K(10), M(12)
                filtered_rows.append([
                    row[0],   # Mã TBMT
                    row[1],   # Tên
                    row[3],   # Giá
                    row[6],   # Tỉnh
                    row[7],   # Hạn nộp
                    row[10],  # Trạng thái
                    row[12] if len(row) > 12 else "",  # Ngày còn lại
                ])

    # Sort theo Ngày còn lại (cột index 6) - số nhỏ lên đầu
    def sort_key(r):
        try:
            return int(r[6]) if r[6] else 99999
        except (ValueError, TypeError):
            return 99999
    filtered_rows.sort(key=sort_key)

    # Ghi data
    if filtered_rows:
        data_to_write = [headers] + filtered_rows
    else:
        data_to_write = [
            headers,
            ["(Chưa có gói thầu nào đang làm/đã nộp HSDT)"] + [""] * 6
        ]

    ws.update(values=data_to_write, range_name='A1', value_input_option='USER_ENTERED')

    # Format header
    ws.format("A1:G1", {
        "backgroundColor": {"red": 0.18, "green": 0.33, "blue": 0.59},
        "textFormat": {
            "foregroundColor": {"red": 1, "green": 1, "blue": 1},
            "bold": True,
        },
        "horizontalAlignment": "CENTER",
    })
    ws.format("C2:C500", {"numberFormat": {"type": "NUMBER", "pattern": "#,##0"}})
    ws.freeze(rows=1)


# ============================================================
# ⚙️ TAB CẤU HÌNH (CONFIG OVERRIDE FROM SHEET)
# ============================================================

CONFIG_TAB_NAME = "⚙️ Cấu hình"


def setup_config_tab(sh):
    """Tạo Tab Cấu hình lần đầu (nếu chưa có).

    Sau khi tạo, KHÔNG ghi đè data nếu user đã edit.
    Chỉ điền giá trị từ config.yaml cho lần đầu.
    """
    import gspread

    try:
        ws = sh.worksheet(CONFIG_TAB_NAME)
        # Tab đã tồn tại - KHÔNG ghi đè
        print(f"  ℹ️ Tab '{CONFIG_TAB_NAME}' đã tồn tại - giữ nguyên")
        return
    except gspread.WorksheetNotFound:
        pass

    # Tab chưa có - tạo mới và điền giá trị mặc định từ YAML
    print(f"  🆕 Tạo Tab '{CONFIG_TAB_NAME}' lần đầu")
    ws = sh.add_worksheet(title=CONFIG_TAB_NAME, rows=60, cols=3)

    f = CONFIG.get("filters", {})
    provinces = CONFIG.get("provinces", [])

    # Đảm bảo có ít nhất 5 ô tỉnh
    while len(provinces) < 5:
        provinces.append("")

    # Layout tab
    data = [
        # Header chính
        ["⚙️ CẤU HÌNH BỘ LỌC", "", ""],
        ["Cột B chứa giá trị - chỉnh ở đây, áp dụng vào lần chạy tiếp theo", "", ""],
        ["", "", ""],

        # Section: Phạm vi
        ["📅 PHẠM VI", "", ""],
        ["Số ngày quét gần nhất", CONFIG.get("days_back", 1), ""],
        ["", "", ""],

        # Section: Giá
        ["💰 GIÁ", "", ""],
        ["Giá tối thiểu (VNĐ)", f.get("price_min", 300_000_000), ""],
        ["Giá tối đa (VNĐ)", f.get("price_max", 5_000_000_000), ""],
        ["", "", ""],

        # Section: Tỉnh - gộp 1 ô, cách nhau dấu phẩy (linh hoạt thêm/bớt)
        ["📍 TỈNH (cách nhau bằng dấu phẩy, để trống = quét toàn quốc)", "", ""],
        ["Danh sách tỉnh", ", ".join(CONFIG.get("provinces", [])), ""],
        ["", "", ""],
        ["", "", ""],
        ["", "", ""],
        ["", "", ""],
        ["", "", ""],

        # Section: Lĩnh vực (checkbox)
        ["📂 LĨNH VỰC", "", ""],
        ["Tư vấn (TV)", "TV" in f.get("fields", []), ""],
        ["Xây lắp (XL)", "XL" in f.get("fields", []), ""],
        ["Hàng hóa (HH)", "HH" in f.get("fields", []), ""],
        ["Phi tư vấn (PTV)", "PTV" in f.get("fields", []), ""],
        ["Hỗn hợp (HHXL)", "HHXL" in f.get("fields", []), ""],
        ["", "", ""],

        # Section: Hình thức (checkbox)
        ["🏷 HÌNH THỨC", "", ""],
        ["Loại trừ Chỉ định thầu (CDT)", "CDT" in f.get("exclude_bid_forms", []), ""],
        ["Chỉ gói trong nước", f.get("domestic_only", True), ""],
        ["", "", ""],

        # Section: Từ khóa tên gói
        ["🔍 TỪ KHÓA TÊN GÓI (cách nhau bằng dấu phẩy)", "", ""],
        ["Bắt buộc", ", ".join(f.get("keywords_must_have", [])), ""],
        ["Loại trừ", ", ".join(f.get("keywords_exclude", [])), ""],
        ["", "", ""],

        # Section: BMT
        ["🏢 BÊN MỜI THẦU (cách nhau bằng dấu phẩy)", "", ""],
        ["Blacklist (luôn loại)", ", ".join(f.get("investors_exclude", []) or []), ""],
        ["Whitelist BMT cụ thể", ", ".join(f.get("investors_must_have", []) or []), ""],
        ["Từ khóa tên BMT", ", ".join(f.get("investor_keywords", []) or []), ""],
    ]

    ws.update(values=data, range_name='A1', value_input_option='USER_ENTERED')

    # Format các section header (background tím)
    section_rows = [1, 4, 7, 11, 18, 25, 29, 33]  # Hàng các section title
    requests_batch = []

    # Header chính (hàng 1) - background tím đậm, chữ trắng
    requests_batch.append({
        "repeatCell": {
            "range": {
                "sheetId": ws.id,
                "startRowIndex": 0, "endRowIndex": 1,
                "startColumnIndex": 0, "endColumnIndex": 3,
            },
            "cell": {
                "userEnteredFormat": {
                    "backgroundColor": {"red": 0.30, "green": 0.20, "blue": 0.55},
                    "textFormat": {
                        "foregroundColor": {"red": 1, "green": 1, "blue": 1},
                        "bold": True,
                        "fontSize": 14
                    },
                    "horizontalAlignment": "CENTER",
                    "verticalAlignment": "MIDDLE",
                }
            },
            "fields": "userEnteredFormat"
        }
    })

    # Hàng mô tả (hàng 2) - chữ xám
    requests_batch.append({
        "repeatCell": {
            "range": {
                "sheetId": ws.id,
                "startRowIndex": 1, "endRowIndex": 2,
                "startColumnIndex": 0, "endColumnIndex": 3,
            },
            "cell": {
                "userEnteredFormat": {
                    "textFormat": {
                        "foregroundColor": {"red": 0.5, "green": 0.5, "blue": 0.5},
                        "italic": True
                    },
                }
            },
            "fields": "userEnteredFormat"
        }
    })

    # Section titles (background xanh nhạt, bold)
    for row_idx in [3, 6, 10, 17, 24, 28, 32]:  # 0-indexed
        requests_batch.append({
            "repeatCell": {
                "range": {
                    "sheetId": ws.id,
                    "startRowIndex": row_idx, "endRowIndex": row_idx + 1,
                    "startColumnIndex": 0, "endColumnIndex": 3,
                },
                "cell": {
                    "userEnteredFormat": {
                        "backgroundColor": {"red": 0.85, "green": 0.92, "blue": 0.98},
                        "textFormat": {
                            "bold": True,
                            "fontSize": 11
                        },
                    }
                },
                "fields": "userEnteredFormat"
            }
        })

    # Merge hàng 1-2 (header + mô tả) qua 3 cột
    requests_batch.append({
        "mergeCells": {
            "range": {
                "sheetId": ws.id,
                "startRowIndex": 0, "endRowIndex": 1,
                "startColumnIndex": 0, "endColumnIndex": 3,
            },
            "mergeType": "MERGE_ALL"
        }
    })
    requests_batch.append({
        "mergeCells": {
            "range": {
                "sheetId": ws.id,
                "startRowIndex": 1, "endRowIndex": 2,
                "startColumnIndex": 0, "endColumnIndex": 3,
            },
            "mergeType": "MERGE_ALL"
        }
    })

    # Set column widths
    requests_batch.extend([
        {
            "updateDimensionProperties": {
                "range": {"sheetId": ws.id, "dimension": "COLUMNS",
                          "startIndex": 0, "endIndex": 1},
                "properties": {"pixelSize": 320},
                "fields": "pixelSize",
            }
        },
        {
            "updateDimensionProperties": {
                "range": {"sheetId": ws.id, "dimension": "COLUMNS",
                          "startIndex": 1, "endIndex": 2},
                "properties": {"pixelSize": 400},
                "fields": "pixelSize",
            }
        },
    ])

    # CHECKBOX cho lĩnh vực (hàng 19-23, cột B)
    # CHECKBOX cho hình thức (hàng 26-27, cột B)
    checkbox_rows = [
        (18, 23),  # Lĩnh vực: TV, XL, HH, PTV, HHXL (0-indexed)
        (25, 27),  # Hình thức: exclude CDT, domestic
    ]
    for start, end in checkbox_rows:
        requests_batch.append({
            "setDataValidation": {
                "range": {
                    "sheetId": ws.id,
                    "startRowIndex": start, "endRowIndex": end,
                    "startColumnIndex": 1, "endColumnIndex": 2,
                },
                "rule": {
                    "condition": {"type": "BOOLEAN"},
                    "strict": True
                }
            }
        })

    # Format số cho cột giá (hàng 8-9)
    requests_batch.append({
        "repeatCell": {
            "range": {
                "sheetId": ws.id,
                "startRowIndex": 7, "endRowIndex": 9,
                "startColumnIndex": 1, "endColumnIndex": 2,
            },
            "cell": {
                "userEnteredFormat": {
                    "numberFormat": {"type": "NUMBER", "pattern": "#,##0"}
                }
            },
            "fields": "userEnteredFormat.numberFormat"
        }
    })

    # Freeze 1 hàng đầu
    requests_batch.append({
        "updateSheetProperties": {
            "properties": {
                "sheetId": ws.id,
                "gridProperties": {"frozenRowCount": 1}
            },
            "fields": "gridProperties.frozenRowCount"
        }
    })

    try:
        sh.batch_update({"requests": requests_batch})
        print(f"  ✅ Tab '{CONFIG_TAB_NAME}' đã được tạo - bạn có thể chỉnh trên Sheet")
    except Exception as e:
        print(f"  ⚠️ Format Tab Cấu hình lỗi: {str(e)[:100]}")


def read_config_from_sheet(sh):
    """Đọc cấu hình từ Tab Cấu hình trên Sheet, override config.yaml.

    Logic: config.yaml là baseline. Nếu Sheet có giá trị khác, dùng Sheet.
    Nếu Sheet rỗng hoặc lỗi, fallback YAML.
    """
    import gspread

    try:
        ws = sh.worksheet(CONFIG_TAB_NAME)
    except gspread.WorksheetNotFound:
        print("  ℹ️ Chưa có Tab Cấu hình - dùng config.yaml")
        return None  # Không có override, dùng YAML

    try:
        # Đọc toàn bộ cột B (giá trị)
        col_b = ws.col_values(2)  # cột thứ 2 (B)
    except Exception as e:
        print(f"  ⚠️ Không đọc được Tab Cấu hình: {e}")
        return None

    # Mapping vị trí (0-indexed của cột B):
    # Row 1 (index 0): header → bỏ qua
    # Row 2 (index 1): mô tả → bỏ qua
    # Row 4 (index 3): "📅 PHẠM VI" → bỏ qua
    # Row 5 (index 4): days_back ← LẤY
    # Row 6 (index 5): rỗng
    # Row 7 (index 6): "💰 GIÁ" → bỏ qua
    # Row 8 (index 7): price_min ← LẤY
    # Row 9 (index 8): price_max ← LẤY
    # ...

    def safe_get(idx, default=""):
        if idx < len(col_b):
            return col_b[idx].strip()
        return default

    def parse_int(val, default):
        try:
            # Xử lý cả số có dấu phẩy (1,000,000)
            cleaned = str(val).replace(",", "").replace(".", "").strip()
            return int(cleaned) if cleaned else default
        except (ValueError, TypeError):
            return default

    def parse_bool(val):
        return str(val).upper() in ["TRUE", "1", "YES", "✓"]

    def parse_list(val):
        if not val:
            return []
        return [item.strip() for item in str(val).split(",") if item.strip()]

    # Đọc giá trị
    overrides = {}

    # days_back (row index 4)
    days_back = parse_int(safe_get(4), CONFIG.get("days_back", 1))
    overrides["days_back"] = days_back

    # price (row index 7, 8)
    price_min = parse_int(safe_get(7), CONFIG["filters"].get("price_min"))
    price_max = parse_int(safe_get(8), CONFIG["filters"].get("price_max"))

    # provinces (row index 11: Danh sách tỉnh - cách nhau bằng dấu phẩy)
    provinces = parse_list(safe_get(11))
    overrides["provinces"] = provinces

    # fields (row index 18-22: TV, XL, HH, PTV, HHXL)
    field_codes = ["TV", "XL", "HH", "PTV", "HHXL"]
    fields = []
    for i, code in enumerate(field_codes):
        if parse_bool(safe_get(18 + i)):
            fields.append(code)

    # exclude_bid_forms (row index 25)
    exclude_bid_forms = []
    if parse_bool(safe_get(25)):
        exclude_bid_forms.append("CDT")

    # domestic_only (row index 26)
    domestic_only = parse_bool(safe_get(26))

    # keywords (row index 29, 30)
    keywords_must_have = parse_list(safe_get(29))
    keywords_exclude = parse_list(safe_get(30))

    # BMT (row index 33, 34, 35)
    investors_exclude = parse_list(safe_get(33))
    investors_must_have = parse_list(safe_get(34))
    investor_keywords = parse_list(safe_get(35))

    # Build filters override
    overrides["filters"] = {
        "price_min": price_min,
        "price_max": price_max,
        "fields": fields if fields else CONFIG["filters"]["fields"],
        "exclude_bid_forms": exclude_bid_forms,
        "domestic_only": domestic_only,
        "keywords_must_have": keywords_must_have if keywords_must_have else CONFIG["filters"].get("keywords_must_have", []),
        "keywords_exclude": keywords_exclude if keywords_exclude else CONFIG["filters"].get("keywords_exclude", []),
        "investors_exclude": investors_exclude,
        "investors_must_have": investors_must_have,
        "investor_keywords": investor_keywords,
    }

    print(f"  ✅ Đã đọc cấu hình từ Tab '{CONFIG_TAB_NAME}'")
    return overrides


def apply_sheet_config_if_available():
    """Đọc Tab Cấu hình và override CONFIG global nếu có."""
    global CONFIG

    gs_config = CONFIG.get("google_sheet", {})
    spreadsheet_id = gs_config.get("spreadsheet_id", "")

    if not spreadsheet_id or "PASTE" in spreadsheet_id:
        return  # Không có Sheet ID, bỏ qua

    creds_file = "credentials.json"
    if not os.path.exists(creds_file):
        return  # Không có credentials, bỏ qua

    try:
        import gspread
        from google.oauth2.service_account import Credentials

        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        creds = Credentials.from_service_account_file(creds_file, scopes=scopes)
        client = gspread.authorize(creds)
        sh = client.open_by_key(spreadsheet_id)

        overrides = read_config_from_sheet(sh)
        if overrides:
            # Merge: Sheet override YAML
            if "days_back" in overrides:
                CONFIG["days_back"] = overrides["days_back"]
            if "provinces" in overrides:
                CONFIG["provinces"] = overrides["provinces"]
            if "filters" in overrides:
                CONFIG["filters"].update(overrides["filters"])
    except Exception as e:
        print(f"  ⚠️ Không thể load config từ Sheet: {str(e)[:100]}")
        print(f"     → Dùng config.yaml")


# ============================================================
# 🚀 MAIN
# ============================================================

def run():
    print(f"\n{'='*70}")
    print(f"🚀 BẮT ĐẦU QUÉT - {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print(f"{'='*70}")

    # Bước đầu: Đọc cấu hình từ Tab "⚙️ Cấu hình" nếu có (override config.yaml)
    print("⚙️ Đang load cấu hình...")
    apply_sheet_config_if_available()

    print(f"💻 Platform: {platform.system()}")
    print(f"📅 Ngày: {CONFIG.get('days_back', 1)} ngày gần nhất")
    print(f"📍 Tỉnh: {', '.join(CONFIG.get('provinces', ['Toàn quốc']))}")
    f = CONFIG["filters"]
    print(f"💰 Giá: {f['price_min']:,} - {f['price_max']:,} VNĐ")
    print(f"📂 Lĩnh vực: {[INVEST_FIELDS.get(c, c) for c in f['fields']]}")

    # Hiển thị filter BMT nếu có
    if f.get("investors_must_have"):
        print(f"🏢 BMT whitelist: {f['investors_must_have']}")
    if f.get("investors_exclude"):
        print(f"🚫 BMT blacklist: {f['investors_exclude']}")
    if f.get("investor_keywords"):
        print(f"🔍 BMT keywords: {f['investor_keywords']}")
    print()

    conn = init_db()
    scraper = TenderScraper()
    stats = {"scanned": 0, "new": 0, "passed": 0, "filtered": 0}
    newly_discovered = set()  # 🆕 notify_no của các gói THỰC SỰ mới xuất hiện trong lần quét này

    try:
        for t in scraper.search_all(keyword=""):
            stats["scanned"] += 1

            already_seen = is_seen(conn, t["notify_no"])
            if not already_seen:
                stats["new"] += 1

            passed, reason = passes_filter(t)
            save(conn, t, passed, reason)

            if passed and not already_seen:
                stats["passed"] += 1
                newly_discovered.add(t["notify_no"])
                short = t['bid_name'][:55] + ("..." if len(t['bid_name']) > 55 else "")
                price_b = t['bid_price'] / 1_000_000_000
                print(f"  ✅ {t['notify_no']} | {price_b:.2f}B | {t['invest_field']:8s} | {t['prov_name'][:15]:15s} | {short}")
            elif not passed:
                stats["filtered"] += 1
    except Exception as e:
        print(f"❌ Lỗi crawl: {e}")
        import traceback
        traceback.print_exc()

    # ============================================================
    # 🔄 RE-FILTER TOÀN BỘ DB với config hiện tại
    # Khi user đổi filter (đặc biệt BMT, tỉnh), gói cũ phải được đánh giá lại
    # ============================================================
    print()
    print("🔄 Re-filter toàn bộ gói trong DB với config hiện tại...")
    refilter_stats = refilter_all_db(conn)
    print(f"   ✅ Pass mới: {refilter_stats['now_pass']:5d} gói")
    print(f"   ❌ Bị loại:  {refilter_stats['now_fail']:5d} gói")
    print(f"   🔄 Đã đổi:   {refilter_stats['changed']:5d} gói (so với lần trước)")

    # ============================================================
    # 🗑️ CLEANUP - Xóa gói đã đóng quá N ngày
    # (Giữ lại gói "Đã nộp" và "Đã trúng")
    # ============================================================
    cleanup_cfg = CONFIG.get("cleanup", {})
    if cleanup_cfg.get("enabled", True):
        delete_after = cleanup_cfg.get("delete_after_days", 7)
        preserve_statuses = cleanup_cfg.get("preserve_statuses", ["Đã nộp", "Đã trúng"])
        print()
        print(f"🗑️ Cleanup gói đã đóng > {delete_after} ngày...")
        print(f"   (Giữ lại trạng thái: {', '.join(preserve_statuses)})")
        cleanup_stats = cleanup_old_tenders(conn)
        print(f"   🗑️ Đã xóa:    {cleanup_stats['deleted']:5d} gói")
        print(f"   💎 Giữ lại:   {cleanup_stats['preserved']:5d} gói (status quan trọng)")

    print(f"\n{'='*70}")
    print(f"✅ HOÀN TẤT QUÉT")
    print(f"{'='*70}")
    print(f"📦 Tổng quét:  {stats['scanned']}")
    print(f"🆕 Gói mới:    {stats['new']}")
    print(f"✅ Qua filter (lần này): {stats['passed']}")
    print(f"❌ Bị lọc:     {stats['filtered']}")

    if CONFIG["google_sheet"].get("auto_upload"):
        print()
        upload_to_gsheet(newly_discovered)

    conn.close()


def refilter_all_db(conn):
    """Re-filter TẤT CẢ gói trong DB với config hiện tại.

    Quan trọng: Khi user đổi config (filter BMT, giá, từ khóa, tỉnh...),
    các gói cũ trong DB phải được đánh giá lại theo filter mới.
    Nếu không, gói cũ vẫn giữ passed_filter=1 dù không còn match filter mới.
    """
    cursor = conn.execute("""
        SELECT notify_no, bid_name, investor_name, bid_price,
               bid_form, bid_form_code, bid_mode,
               invest_field, invest_field_code,
               location, prov_code, prov_name, prov_names_all,
               close_date, open_date, public_date,
               is_domestic, passed_filter
        FROM tenders
    """)

    all_rows = cursor.fetchall()
    stats = {"now_pass": 0, "now_fail": 0, "changed": 0}
    updates = []

    for row in all_rows:
        prov_name = row[11] or ""
        prov_names_all_raw = row[12] or ""
        # 🆕 Khôi phục list tỉnh từ chuỗi lưu trong DB; fallback về prov_name đơn cho record cũ
        prov_names_all = [p for p in prov_names_all_raw.split(",") if p] if prov_names_all_raw else \
            ([prov_name] if prov_name else [])

        # Build tender dict từ DB row
        t = {
            "notify_no": row[0],
            "bid_name": row[1] or "",
            "investor_name": row[2] or "",
            "bid_price": row[3] or 0,
            "bid_form": row[4] or "",
            "bid_form_code": row[5] or "",
            "bid_mode": row[6] or "",
            "invest_field": row[7] or "",
            "invest_field_code": row[8] or "",
            "location": row[9] or "",
            "prov_code": row[10] or "",
            "prov_name": prov_name,
            "prov_names_all": prov_names_all,  # 🆕
            "close_date": row[13] or "",
            "open_date": row[14] or "",
            "public_date": row[15] or "",
            "is_domestic": row[16] or 0,
        }
        old_passed = row[17] or 0

        # Apply filter mới
        passed, reason = passes_filter(t)
        new_passed = 1 if passed else 0

        # Đếm thay đổi
        if new_passed != old_passed:
            stats["changed"] += 1

        if new_passed == 1:
            stats["now_pass"] += 1
        else:
            stats["now_fail"] += 1

        # Chỉ update nếu khác
        if new_passed != old_passed:
            updates.append((new_passed, reason, row[0]))

    # Batch update
    if updates:
        conn.executemany(
            "UPDATE tenders SET passed_filter=?, filter_reason=? WHERE notify_no=?",
            updates
        )
        conn.commit()

    return stats


def cleanup_old_tenders(conn):
    """Xóa vĩnh viễn các gói thầu đã đóng quá N ngày (mặc định 7).

    GIỮ LẠI gói có status quan trọng:
    - "Đã nộp" → đã nộp HSDT, cần track kết quả
    - "Đã trúng" → đã trúng, lưu vĩnh viễn

    Đọc Sheet để lấy status (vì status do user edit, không lưu trong DB).

    AN TOÀN: Nếu không đọc được Sheet, SKIP cleanup để tránh mất gói quan trọng.
    """
    cleanup_cfg = CONFIG.get("cleanup", {})

    if not cleanup_cfg.get("enabled", True):
        return {"deleted": 0, "preserved": 0, "skipped": 0}

    delete_after = cleanup_cfg.get("delete_after_days", 7)
    preserve_statuses = cleanup_cfg.get("preserve_statuses", ["Đã nộp", "Đã trúng"])

    today = datetime.now().date()
    cutoff_date_str = (today - timedelta(days=delete_after)).strftime("%Y-%m-%d")

    # Bước 1: Đọc status từ Google Sheet (vì DB không lưu status)
    # Cấu trúc Sheet: cột A = Mã TBMT, cột K (index 10) = Trạng thái
    sheet_statuses, read_ok = read_statuses_from_sheet()

    # ⚠️ AN TOÀN: Nếu đọc Sheet fail (read_ok=False), SKIP cleanup
    # Tránh trường hợp xóa nhầm gói "Đã nộp" / "Đã trúng" vì không đọc được status
    if not read_ok:
        print("  ⚠️ Không đọc được Sheet → SKIP cleanup (để an toàn)")
        return {"deleted": 0, "preserved": 0, "skipped": -1}

    # Bước 2: Tìm các gói đã đóng quá N ngày
    cursor = conn.execute("""
        SELECT notify_no, close_date
        FROM tenders
        WHERE passed_filter=1
          AND close_date != ''
          AND substr(close_date, 1, 10) < ?
    """, (cutoff_date_str,))

    candidates = cursor.fetchall()

    if not candidates:
        return {"deleted": 0, "preserved": 0, "skipped": 0}

    stats = {"deleted": 0, "preserved": 0, "skipped": 0}
    to_delete = []

    for row in candidates:
        notify_no = row[0]
        status = sheet_statuses.get(notify_no, "Mới")

        # Check preserve
        if status in preserve_statuses:
            stats["preserved"] += 1
            print(f"  💎 Giữ lại: {notify_no} (Trạng thái: {status})")
            continue

        # Đánh dấu xóa
        to_delete.append(notify_no)
        stats["deleted"] += 1

    # Batch delete
    if to_delete:
        placeholders = ",".join(["?"] * len(to_delete))
        conn.execute(f"DELETE FROM tenders WHERE notify_no IN ({placeholders})", to_delete)
        conn.commit()

    return stats


def read_statuses_from_sheet():
    """Đọc cột Trạng thái từ Tab 'Gói thầu' để biết user đã đánh dấu gì.

    Trả về tuple (statuses_dict, success_bool).
    - statuses_dict: dict {notify_no: status}
    - success_bool: True nếu đọc OK, False nếu lỗi
    """
    statuses = {}

    gs_config = CONFIG.get("google_sheet", {})
    spreadsheet_id = gs_config.get("spreadsheet_id", "")
    sheet_name = gs_config.get("sheet_name", "Gói thầu")

    if not spreadsheet_id or "PASTE" in spreadsheet_id:
        return statuses, False

    creds_file = "credentials.json"
    if not os.path.exists(creds_file):
        return statuses, False

    try:
        import gspread
        from google.oauth2.service_account import Credentials

        scopes = ["https://www.googleapis.com/auth/spreadsheets"]
        creds = Credentials.from_service_account_file(creds_file, scopes=scopes)
        client = gspread.authorize(creds)
        sh = client.open_by_key(spreadsheet_id)
        ws = sh.worksheet(sheet_name)

        # Đọc cột A (notify_no) và cột K (status)
        col_a = ws.col_values(1)
        col_k = ws.col_values(11)

        # Bỏ qua header (dòng 1)
        for i in range(1, min(len(col_a), len(col_k))):
            notify_no = col_a[i].strip() if i < len(col_a) else ""
            status = col_k[i].strip() if i < len(col_k) else ""
            if notify_no and status:
                statuses[notify_no] = status

        print(f"  ℹ️ Đã đọc {len(statuses)} trạng thái từ Sheet")
        return statuses, True
    except Exception as e:
        print(f"  ⚠️ Không đọc được status từ Sheet: {str(e)[:100]}")
        return statuses, False


if __name__ == "__main__":
    run()

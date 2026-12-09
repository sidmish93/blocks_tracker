import json
import threading
import time
from pathlib import Path

from curl_cffi import requests
from curl_cffi.const import CurlIpResolve, CurlOpt

from .config import CACHE_DIR, REQUEST_TIMEOUT

# NSE answers www.nseindia.com and, since the 2026 move, www.nseindia.in.
# A datacentre address is often refused on one of them and accepted on the other.
NSE_HOMES = (
    "https://www.nseindia.com/",
    "https://www.nseindia.in/",
)
NSE_HOME = NSE_HOMES[0]
NSE_REPORT_PAGE = "https://www.nseindia.com/report-detail/display-bulk-and-block-deals"

# Profiles that curl_cffi 0.17 can present. "chrome" is the current Chrome.
# The hosted build used to pin 0.15, whose older fingerprint NSE now refuses.
_NSE_PROFILES = ("chrome", "chrome146", "safari184")

# A missing resource does not recover by trying again. NSE's 403 does, and that
# path retries on its own; these statuses are final for the other clients.
_NO_RETRY_STATUS = {401, 403, 404}

# A curl handle cannot be shared between threads, and company metrics are fetched
# on a pool, so every thread keeps its own sessions and its own NSE cookies.
_local = threading.local()
_cache_lock = threading.Lock()


def _new_session(impersonate: str = "chrome"):
    session = requests.Session(impersonate=impersonate)
    session.headers.update({"Accept-Language": "en-US,en;q=0.9"})
    return session


def _refused_body(text: str) -> bool:
    """Akamai sometimes answers 200 with a block page instead of the file."""
    sample = (text or "").lstrip()[:1200].lower()
    if not sample.startswith("<"):
        return False
    return "access denied" in sample or "edgesuite" in sample or "request blocked" in sample


def nse_url_for_home(url: str, home: str) -> str:
    """Keep the path, send it to whichever NSE host actually issued the cookies."""
    root = home.rstrip("/")
    for origin in ("https://www.nseindia.com", "https://www.nseindia.in"):
        if url.startswith(origin):
            return root + url[len(origin):]
    return url


def _new_nse_session(impersonate: str):
    # Cloud hosts often reach NSE over IPv6, and that address is the one NSE refuses.
    return requests.Session(
        impersonate=impersonate,
        curl_options={CurlOpt.IPRESOLVE: CurlIpResolve.V4},
    )


def _open_nse_session(impersonate: str, home: str):
    """Cookies from the public pages. A 403 here means this jar must be thrown away."""
    try:
        session = _new_nse_session(impersonate)
    except Exception:
        return None
    session.headers.update({"Accept-Language": "en-IN,en;q=0.9"})
    report = home.rstrip("/") + "/report-detail/display-bulk-and-block-deals"
    try:
        home_response = session.get(home, timeout=REQUEST_TIMEOUT)
        if home_response.status_code != 200:
            return None
        report_response = session.get(report, timeout=REQUEST_TIMEOUT)
        if report_response.status_code != 200:
            return None
    except Exception:
        return None
    session.headers.update(
        {"Referer": report, "Accept": "*/*", "X-Requested-With": "XMLHttpRequest"}
    )
    return session


def reset_nse_session():
    _local.nse = None
    _local.nse_home = None


def bse_session():
    session = getattr(_local, "bse", None)
    if session is None:
        session = _new_session()
        session.headers.update(
            {
                "Referer": "https://www.bseindia.com/",
                "Origin": "https://www.bseindia.com",
                "Accept": "application/json, text/plain, */*",
            }
        )
        _local.bse = session
    return session


def nse_get_text(url: str, attempts: int = 3) -> str:
    last_error = "HTTP 403"
    for attempt in range(attempts):
        session = getattr(_local, "nse", None)
        home = getattr(_local, "nse_home", None)
        if session is None or not home:
            shift = attempt % len(NSE_HOMES)
            order = NSE_HOMES[shift:] + NSE_HOMES[:shift]
            profile = _NSE_PROFILES[attempt % len(_NSE_PROFILES)]
            session = None
            home = None
            for candidate in order:
                opened = _open_nse_session(profile, candidate)
                if opened is not None:
                    session = opened
                    home = candidate
                    break
            if session is None:
                last_error = "HTTP 403"
                if attempt + 1 < attempts:
                    time.sleep(1 + attempt)
                continue
        try:
            response = session.get(nse_url_for_home(url, home), timeout=REQUEST_TIMEOUT)
        except Exception as exc:  # network hiccups are common against NSE
            last_error = repr(exc)
            reset_nse_session()
            if attempt + 1 < attempts:
                time.sleep(1 + attempt)
            continue
        if response.status_code == 200 and not _refused_body(response.text):
            _local.nse = session
            _local.nse_home = home
            return response.text
        last_error = f"HTTP {response.status_code}"
        # This jar is the one NSE refused. The next attempt starts clean.
        reset_nse_session()
        if response.status_code in {401, 404}:
            break
        if attempt + 1 < attempts:
            time.sleep(1 + attempt)
    # Keep the message short for the UI — the full URL is noise for readers.
    raise RuntimeError(f"NSE request failed ({last_error})")


def bse_get_json(url: str, attempts: int = 3):
    last_error = None
    for attempt in range(attempts):
        try:
            response = bse_session().get(url, timeout=REQUEST_TIMEOUT)
            if response.status_code == 200:
                return response.json()
            last_error = f"HTTP {response.status_code}"
            if response.status_code in _NO_RETRY_STATUS:
                break
        except Exception as exc:
            last_error = repr(exc)
        if attempt + 1 < attempts:
            time.sleep(1 + attempt)
    raise RuntimeError(f"BSE request failed ({last_error})")


def plain_session():
    session = getattr(_local, "plain", None)
    if session is None:
        session = _new_session()
        _local.plain = session
    return session


def plain_get_text(url: str, attempts: int = 3) -> str:
    last_error = None
    for attempt in range(attempts):
        try:
            response = plain_session().get(url, timeout=REQUEST_TIMEOUT)
            if response.status_code == 200:
                return response.text
            last_error = f"HTTP {response.status_code}"
            if response.status_code in _NO_RETRY_STATUS:
                break
        except Exception as exc:
            last_error = repr(exc)
        if attempt + 1 < attempts:
            time.sleep(1 + attempt)
    raise RuntimeError(f"Request failed ({last_error}): {url}")


def cache_path(name: str) -> Path:
    return CACHE_DIR / name


def read_cache(name: str, ttl_seconds: int):
    path = cache_path(name)
    if not path.exists():
        return None
    if time.time() - path.stat().st_mtime > ttl_seconds:
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def write_cache(name: str, payload) -> None:
    path = cache_path(name)
    # Written via a temporary file so a concurrent reader never sees half a file.
    temporary = path.with_name(f"{path.name}.{threading.get_ident()}.tmp")
    try:
        temporary.write_text(json.dumps(payload), encoding="utf-8")
        with _cache_lock:
            temporary.replace(path)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
            pass

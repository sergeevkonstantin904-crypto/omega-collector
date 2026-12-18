# core/fetch_live.py
"""Живой fetch-слой OMEGA collector v2.

Политика: только публичные страницы, вежливый User-Agent,
таймаут, один повтор с паузой, gzip. Без JS-рендера — если
источник отдаёт пустую оболочку, фиксируем health, а не падаем.
"""
import gzip
import io
import time
import urllib.error
import urllib.request

UA = "omega-collector/2.0 (+github.com/sergeevkonstantin904-crypto/omega-collector)"


class FetchError(RuntimeError):
    pass


def fetch(url: str, timeout: float = 15.0, retries: int = 1) -> str:
    """Скачивает публичную страницу, возвращает текст HTML."""
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml",
        "Accept-Encoding": "gzip",
    })
    last_exc = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.GzipFile(fileobj=io.BytesIO(raw)).read()
                return raw.decode("utf-8", errors="replace")
        except Exception as e:  # URLError, HTTPError, TimeoutError, OSError
            last_exc = e
            if attempt < retries:
                time.sleep(3)
    raise FetchError(f"fetch failed: {url}: {last_exc}")

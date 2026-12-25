"""Read the visible translation on Yandex in a temporary browser context."""
from concurrent.futures import Future
from contextlib import ExitStack
from queue import Empty, Queue
from threading import Lock, Thread
from time import monotonic
from urllib.parse import parse_qs, urlencode, urlsplit


class SiteUnavailable(RuntimeError):
    pass


def page_url(text, source, target):
    query = urlencode({"source_lang": source, "target_lang": target, "text": text})
    return "https://translate.yandex.ru/?" + query


_SOURCE = '[role="textbox"][aria-label="Оригинал"]:visible'
_RESULT = '[role="textbox"][aria-label="Перевод"]:visible'


def _matches(page, source, target):
    location = urlsplit(page.url)
    query = parse_qs(location.query)
    return (location.scheme == "https" and location.hostname == "translate.yandex.ru"
            and query.get("source_lang") == [source] and query.get("target_lang") == [target])


def _read_page(page, text, source, target, *, reuse=False):
    original = page.locator(_SOURCE)
    translated = page.locator(_RESULT)
    if reuse:
        if not _matches(page, source, target):
            raise SiteUnavailable("Направление перевода изменилось")
        page.bring_to_front()
        # Dismiss only the optional onboarding tooltip.
        ok = page.get_by_role("button", name="Понятно", exact=True)
        if ok.count():
            ok.first.click(timeout=900)
        field = original.first
        field.focus(timeout=1000)
        if field.inner_text(timeout=1000).strip() or translated.first.inner_text(timeout=1000).strip():
            field.press("Control+a", timeout=1000)
            field.press("Backspace", timeout=1000)
            # Never accept the last result while the site refreshes its input.
            deadline = monotonic() + 1.5
            while field.inner_text(timeout=500).strip() or translated.first.inner_text(timeout=500).strip():
                if monotonic() >= deadline:
                    raise SiteUnavailable("Не удалось очистить предыдущий перевод")
                page.wait_for_timeout(40)
        if not _matches(page, source, target):
            raise SiteUnavailable("Страница перевода изменилась")
        page.keyboard.insert_text(text)
    else:
        page.goto(page_url(text, source, target), wait_until="domcontentloaded", timeout=12000)
    deadline = monotonic() + 10
    previous = ""
    while monotonic() < deadline:
        page.wait_for_timeout(90)
        # Initial navigation can pass through an automatic browser check.
        # Never interact with a challenge or read its content as a translation.
        if not _matches(page, source, target) or not translated.count():
            continue
        if not original.count():
            continue
        current = original.first.inner_text(timeout=1000)
        if current.split() != text.split():
            previous = ""
            continue
        if not text:
            ok = page.get_by_role("button", name="Понятно", exact=True)
            if ok.count():
                ok.first.click(timeout=900)
            return ""
        result = translated.first.inner_text(timeout=1000).strip()
        if result and result == previous:
            return result
        previous = result
    raise SiteUnavailable("Нет готового перевода на сайте")


def _launch(stack):
    from playwright.sync_api import Error, sync_playwright

    engine = stack.enter_context(sync_playwright())
    for channel in ("msedge", "chrome"):
        try:
            browser = engine.chromium.launch(
                channel=channel, headless=True, chromium_sandbox=True, timeout=8000
            )
        except Error:
            continue
        stack.callback(browser.close)
        return browser
    raise SiteUnavailable("Не удалось запустить Edge или Chrome")


_jobs = Queue()
_lock = Lock()
_thread = None


def _worker():
    # Keep at most two language pairs, each in its own temporary context.
    pages = {}
    with ExitStack() as stack:
        browser = None
        while True:
            try:
                job = _jobs.get(timeout=180 if browser else None)
            except Empty:
                pages.clear()
                stack.close()
                browser = None
                continue
            if job is None:
                return
            future, text, source, target = job
            if not future.set_running_or_notify_cancel():
                continue
            pair = source, target
            try:
                if browser is None or not browser.is_connected():
                    pages.clear()
                    stack.close()
                    browser = _launch(stack)
                page = pages.pop(pair, None)
                result = ""
                if page is not None and text:
                    try:
                        result = _read_page(page, text, source, target, reuse=True)
                    except Exception:
                        page.close()
                        page = None
                if page is None:
                    if len(pages) >= 2:
                        pages.pop(next(iter(pages))).close()
                    # browser.new_page owns its context and closes it with the page.
                    page = browser.new_page(locale="ru-RU")
                    try:
                        result = _read_page(page, text, source, target)
                    except Exception:
                        page.close()
                        raise
                pages[pair] = page
                future.set_result(result)
            except Exception:
                # Playwright errors can include the full URL and selected text.
                if browser is None:
                    stack.close()
                future.set_exception(SiteUnavailable("Перевод через сайт недоступен"))


def _submit(text, source, target):
    global _thread
    future = Future()
    with _lock:
        if _thread is None or not _thread.is_alive():
            _thread = Thread(target=_worker, name="YandexWeb", daemon=True)
            _thread.start()
        _jobs.put((future, text, source, target))
    return future


def warm_up(target):
    _submit("", "ru" if target == "en" else "en", target)


def translate(text, source, target):
    if not text.strip() or len(text) > 10000:
        raise SiteUnavailable("Текст вне диапазона веб-формы")
    future = _submit(text, source, target)
    try:
        return future.result(timeout=30)
    except TimeoutError:
        future.cancel()
        raise SiteUnavailable("Истекло время ожидания сайта") from None


def close():
    if _thread and _thread.is_alive():
        _jobs.put(None)
        _thread.join(timeout=2)

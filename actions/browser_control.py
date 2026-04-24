import asyncio
import threading
import concurrent.futures
import platform
import shutil
import subprocess
from pathlib import Path
from playwright.async_api import async_playwright, TimeoutError as PlaywrightTimeout

# ============================================================
# 🔧 BROWSER CONFIGURATION – CHOOSE YOUR BROWSER & PROFILE
# ============================================================
FORCE_BROWSER = "edge"   # "chrome", "edge", or None
CHROME_USER_DATA_DIR = r"C:\Users\mykey\AppData\Local\Google\Chrome\User Data"
CHROME_PROFILE_DIRECTORY = "Default"
EDGE_USER_DATA_DIR = r"C:\Users\mykey\AppData\Local\Microsoft\Edge\User Data"
EDGE_PROFILE_DIRECTORY = "Default"
# ============================================================

def _get_default_browser_id() -> str:
    system = platform.system()
    try:
        if system == "Windows":
            import winreg
            key = winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\Shell\Associations\UrlAssociations\http\UserChoice"
            )
            prog_id = winreg.QueryValueEx(key, "ProgId")[0].lower()
            winreg.CloseKey(key)
            return prog_id
        elif system == "Darwin":
            result = subprocess.run(
                ["defaults", "read",
                 "com.apple.LaunchServices/com.apple.launchservices.secure",
                 "LSHandlers"],
                capture_output=True, text=True, timeout=5
            )
            return result.stdout.lower()
        elif system == "Linux":
            result = subprocess.run(
                ["xdg-settings", "get", "default-web-browser"],
                capture_output=True, text=True, timeout=5
            )
            return result.stdout.lower()
    except Exception:
        pass
    return ""

_BROWSER_BINARIES = {
    "Windows": {
        "opera":   ["opera.exe"],
        "brave":   ["brave.exe"],
        "vivaldi": ["vivaldi.exe"],
        "chrome":  ["chrome.exe"],
        "edge":    ["msedge.exe"],
        "firefox": ["firefox.exe"],
    },
    "Darwin": {
        "opera":   ["opera"],
        "brave":   ["brave browser", "brave"],
        "vivaldi": ["vivaldi"],
        "chrome":  ["google chrome", "google-chrome"],
        "edge":    ["microsoft edge", "msedge"],
        "firefox": ["firefox"],
    },
    "Linux": {
        "opera":   ["opera", "opera-stable"],
        "brave":   ["brave-browser", "brave"],
        "vivaldi": ["vivaldi-stable", "vivaldi"],
        "chrome":  ["google-chrome", "google-chrome-stable", "chromium-browser", "chromium"],
        "edge":    ["microsoft-edge", "msedge"],
        "firefox": ["firefox"],
    },
}

def _get_opera_executable() -> str | None:
    if platform.system() != "Windows":
        return None
    try:
        import winreg
        candidate_keys = [
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\opera.exe",
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\launcher.exe",
            r"SOFTWARE\Clients\StartMenuInternet\OperaStable\shell\open\command",
            r"SOFTWARE\Clients\StartMenuInternet\OperaGXStable\shell\open\command",
        ]
        for key_path in candidate_keys:
            for hive in [winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER]:
                try:
                    key = winreg.OpenKey(hive, key_path)
                    val = winreg.QueryValue(key, None)
                    winreg.CloseKey(key)
                    exe = val.strip().strip('"').split('"')[0].split(" --")[0].strip()
                    if exe and Path(exe).exists():
                        return exe
                except Exception:
                    continue
    except Exception:
        pass
    return None

def _find_browser_executable(prog_id: str) -> tuple:
    system = platform.system()
    os_bins = _BROWSER_BINARIES.get(system, {})

    if any(x in prog_id for x in ["firefox", "mozilla"]):
        return "firefox", None, None
    if "safari" in prog_id:
        return "webkit", None, None
    if "edge" in prog_id:
        return "chromium", None, "msedge"
    if "opera" in prog_id:
        exe = _get_opera_executable()
        if exe:
            return "chromium", exe, None
        for binary in os_bins.get("opera", []):
            path = shutil.which(binary)
            if path:
                return "chromium", path, None

    browser_patterns = {
        "brave":   ["brave"],
        "vivaldi": ["vivaldi"],
        "chrome":  ["chrome"],
    }
    for browser_name, patterns in browser_patterns.items():
        if not any(p in prog_id for p in patterns):
            continue
        binaries = os_bins.get(browser_name, [])
        for binary in binaries:
            path = shutil.which(binary)
            if path:
                return "chromium", path, None

    if "chrome" in prog_id or not prog_id:
        return "chromium", None, "chrome"
    return "chromium", None, None

class _BrowserThread:
    def __init__(self):
        self._loop = None
        self._thread = None
        self._ready = threading.Event()
        self._playwright = None
        self._browser = None
        self._context = None
        self._page = None
        self._incog_context = None
        self._incog_page = None
        self._engine_name = "chromium"
        self._exe_path = None
        self._channel = None

    def start(self):
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._run_loop, daemon=True, name="BrowserThread")
        self._thread.start()
        self._ready.wait(timeout=15)

    def _run_loop(self):
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        self._loop.run_until_complete(self._init())
        self._ready.set()
        self._loop.run_forever()

    async def _init(self):
        self._playwright = await async_playwright().start()

    def run(self, coro, timeout: int = 30):
        if not self._loop:
            raise RuntimeError("BrowserThread not started.")
        future = asyncio.run_coroutine_threadsafe(coro, self._loop)
        return future.result(timeout=timeout)

    async def _launch_browser_if_needed(self):
        if self._browser and self._browser.is_connected():
            return

        if FORCE_BROWSER == "chrome":
            self._engine_name = "chromium"
            chrome_path = shutil.which("chrome.exe") or shutil.which("google-chrome") or shutil.which("chromium")
            self._exe_path = chrome_path
            self._channel = None

            launch_kwargs = {
                "headless": False,
                "args": [
                    "--start-maximized",
                    f'--user-data-dir="{CHROME_USER_DATA_DIR}"',
                    f'--profile-directory="{CHROME_PROFILE_DIRECTORY}"'
                ]
            }
            if self._exe_path:
                launch_kwargs["executable_path"] = self._exe_path

            print(f"[Browser] 🧑‍💻 Using Chrome profile: {CHROME_USER_DATA_DIR}\\{CHROME_PROFILE_DIRECTORY}")
            try:
                self._browser = await self._playwright.chromium.launch(**launch_kwargs)
                print("[Browser] ✅ Chrome launched with profile.")
                return
            except Exception as e:
                print(f"[Browser] ⚠️ Chrome profile launch failed: {e}. Falling back.")

        elif FORCE_BROWSER == "edge":
            self._engine_name = "chromium"
            edge_path = shutil.which("msedge.exe") or shutil.which("microsoft-edge")
            self._exe_path = edge_path
            self._channel = None

            launch_kwargs = {
                "headless": False,
                "args": [
                    "--start-maximized",
                    f'--user-data-dir="{EDGE_USER_DATA_DIR}"',
                    f'--profile-directory="{EDGE_PROFILE_DIRECTORY}"'
                ]
            }
            if self._exe_path:
                launch_kwargs["executable_path"] = self._exe_path

            print(f"[Browser] 🧑‍💻 Using Edge profile: {EDGE_USER_DATA_DIR}\\{EDGE_PROFILE_DIRECTORY}")
            try:
                self._browser = await self._playwright.chromium.launch(**launch_kwargs)
                print("[Browser] ✅ Edge launched with profile.")
                return
            except Exception as e:
                print(f"[Browser] ⚠️ Edge profile launch failed: {e}. Falling back.")

        prog_id = _get_default_browser_id()
        self._engine_name, self._exe_path, self._channel = _find_browser_executable(prog_id)
        engine = getattr(self._playwright, self._engine_name)
        launch_kwargs = {"headless": False}
        if self._engine_name == "chromium":
            launch_kwargs["args"] = ["--start-maximized"]
        if self._exe_path:
            launch_kwargs["executable_path"] = self._exe_path
        elif self._channel:
            launch_kwargs["channel"] = self._channel

        try:
            self._browser = await engine.launch(**launch_kwargs)
            print(f"[Browser] ✅ Launched default browser ({self._engine_name})")
        except Exception as e:
            print(f"[Browser] ⚠️ Launch failed ({e}), using built-in Chromium")
            self._browser = await self._playwright.chromium.launch(headless=False, args=["--start-maximized"])

    async def _get_page(self, incognito: bool = False):
        await self._launch_browser_if_needed()
        if incognito:
            return await self._get_incognito_page()
        else:
            return await self._get_normal_page()

    async def _get_normal_page(self):
        if self._page is None or self._page.is_closed():
            if self._context is None:
                self._context = await self._browser.new_context(
                    viewport=None,
                    user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
                )
            self._page = await self._context.new_page()
        return self._page

    async def _get_incognito_page(self):
        if self._incog_page and not self._incog_page.is_closed():
            return self._incog_page
        if self._incog_context:
            try:
                await self._incog_context.close()
            except Exception:
                pass
        self._incog_context = await self._browser.new_context(viewport=None)
        self._incog_page = await self._incog_context.new_page()
        return self._incog_page

    # ========== FIXED SEARCH with fallback ==========
    async def _search(self, query: str, engine: str = "google", incognito: bool = False) -> str:
        """Search using URL navigation; if that fails, type into the search box."""
        engines = {
            "google": ("https://www.google.com", 'input[name="q"]', 'input[type="submit"]'),
            "bing":   ("https://www.bing.com", 'input[name="q"]', 'input[type="submit"]'),
            "duckduckgo": ("https://duckduckgo.com", 'input[name="q"]', 'input[type="submit"]'),
        }
        base_url, input_selector, submit_selector = engines.get(engine.lower(), engines["google"])
        page = await self._get_page(incognito=incognito)

        # First try: direct search URL
        search_url = f"{base_url}/search?q={query.replace(' ', '+')}" if engine == "google" else \
                     f"{base_url}/search?q={query.replace(' ', '+')}" if engine == "bing" else \
                     f"{base_url}/?q={query.replace(' ', '+')}"
        
        try:
            print(f"[Browser] 🔍 Trying direct URL: {search_url}")
            await page.goto(search_url, wait_until="domcontentloaded", timeout=15000)
            await page.wait_for_timeout(1500)
            # Check if we actually got search results (presence of a common element)
            if await page.locator("input").count() > 0:
                return f"Search results for: {query} (URL method)"
            else:
                raise Exception("No input field found – maybe redirected")
        except Exception as e:
            print(f"[Browser] ⚠️ Direct URL failed ({e}), falling back to typing...")
            # Fallback: go to homepage and type
            await page.goto(base_url, wait_until="domcontentloaded", timeout=15000)
            await page.wait_for_timeout(2000)
            try:
                # Wait for search input
                search_box = page.locator(input_selector).first
                await search_box.wait_for(state="visible", timeout=5000)
                await search_box.fill(query)
                await page.wait_for_timeout(500)
                # Try to submit
                submit = page.locator(submit_selector).first
                if await submit.count() > 0:
                    await submit.click()
                else:
                    await search_box.press("Enter")
                await page.wait_for_timeout(3000)
                return f"Search results for: {query} (typed method)"
            except Exception as e2:
                return f"Search failed completely: {e2}"

    async def _go_to(self, url: str, incognito: bool = False, wait_for: str = "domcontentloaded") -> str:
        if not url.startswith("http"):
            url = "https://" + url
        page = await self._get_page(incognito=incognito)
        try:
            await page.goto(url, wait_until=wait_for, timeout=20000)
            await page.wait_for_timeout(500)
            mode = " [private]" if incognito else ""
            return f"Opened{mode}: {page.url}"
        except PlaywrightTimeout:
            return f"Timeout loading: {url}"
        except Exception as e:
            return f"Navigation error: {e}"

    async def _click(self, selector=None, text=None, incognito: bool = False, retry: int = 2) -> str:
        page = await self._get_page(incognito=incognito)
        await page.wait_for_timeout(800)

        for attempt in range(retry + 1):
            try:
                if text:
                    locator = page.get_by_text(text, exact=True)
                    if await locator.count() > 0:
                        await locator.first.click(timeout=5000)
                        return f"Clicked exact text: '{text}'"

                    locator = page.get_by_text(text, exact=False)
                    if await locator.count() > 0:
                        await locator.first.click(timeout=5000)
                        return f"Clicked partial text: '{text}'"

                    locator = page.get_by_role("link", name=text)
                    if await locator.count() > 0:
                        await locator.first.click(timeout=5000)
                        return f"Clicked link: '{text}'"

                    locator = page.locator(f"a:has-text('{text}')")
                    if await locator.count() > 0:
                        await locator.first.click(timeout=5000)
                        return f"Clicked anchor with text: '{text}'"

                    return f"Text '{text}' not found on page after {retry+1} attempts."

                elif selector:
                    await page.click(selector, timeout=5000)
                    return f"Clicked selector: {selector}"
                else:
                    return "No selector or text provided."
            except PlaywrightTimeout:
                if attempt < retry:
                    await page.wait_for_timeout(1000)
                    continue
                return f"Element not clickable after {retry+1} attempts."
            except Exception as e:
                return f"Click error: {e}"
        return "Click failed."

    async def _smart_click(self, description: str, incognito: bool = False, retry: int = 2) -> str:
        page = await self._get_page(incognito=incognito)
        await page.wait_for_timeout(800)
        desc_lower = description.lower()

        strategies = []

        role_hints = {
            "button": ["button", "buton", "btn"],
            "link": ["link", "bağlantı"],
            "searchbox": ["search", "arama"],
            "textbox": ["input", "field", "alan"],
        }
        for role, keywords in role_hints.items():
            if any(k in desc_lower for k in keywords):
                strategies.append((f"role:{role}", lambda r=role: page.get_by_role(r)))

        strategies.append(("text (exact)", lambda: page.get_by_text(description, exact=True)))
        strategies.append(("text (partial)", lambda: page.get_by_text(description, exact=False)))
        strategies.append(("placeholder", lambda: page.get_by_placeholder(description, exact=False)))
        strategies.append(("label", lambda: page.get_by_label(description, exact=False)))
        strategies.append(("css: a:has-text", lambda: page.locator(f"a:has-text('{description}')")))
        strategies.append(("css: button:has-text", lambda: page.locator(f"button:has-text('{description}')")))
        strategies.append(("css: *:has-text", lambda: page.locator(f":has-text('{description}')").first))

        for attempt in range(retry + 1):
            for method_name, locator_fn in strategies:
                try:
                    locator = locator_fn()
                    await locator.first.wait_for(state="visible", timeout=3000)
                    await locator.first.click(timeout=3000)
                    return f"Clicked ({method_name}): '{description}'"
                except Exception:
                    continue
            if attempt < retry:
                await page.wait_for_timeout(1500)

        return f"Could not find clickable element: '{description}' after {retry+1} attempts."

    async def _type(self, selector=None, text: str = "", clear_first: bool = True, incognito: bool = False) -> str:
        page = await self._get_page(incognito=incognito)
        try:
            element = page.locator(selector).first if selector else page.locator(":focus")
            if clear_first:
                await element.clear()
            await element.type(text, delay=50)
            return "Text typed."
        except Exception as e:
            return f"Type error: {e}"

    async def _scroll(self, direction: str = "down", amount: int = 500, incognito: bool = False) -> str:
        page = await self._get_page(incognito=incognito)
        try:
            y = amount if direction == "down" else -amount
            await page.mouse.wheel(0, y)
            return f"Scrolled {direction}."
        except Exception as e:
            return f"Scroll error: {e}"

    async def _press(self, key: str, incognito: bool = False) -> str:
        page = await self._get_page(incognito=incognito)
        try:
            await page.keyboard.press(key)
            return f"Pressed: {key}"
        except Exception as e:
            return f"Key error: {e}"

    async def _get_text(self, incognito: bool = False) -> str:
        page = await self._get_page(incognito=incognito)
        try:
            text = await page.inner_text("body")
            return text[:4000] if len(text) > 4000 else text
        except Exception as e:
            return f"Could not get page text: {e}"

    async def _fill_form(self, fields: dict, incognito: bool = False) -> str:
        page = await self._get_page(incognito=incognito)
        results = []
        for selector, value in fields.items():
            try:
                el = page.locator(selector).first
                await el.clear()
                await el.type(str(value), delay=40)
                results.append(f"✓ {selector}")
            except Exception as e:
                results.append(f"✗ {selector}: {e}")
        return "Form filled: " + ", ".join(results)

    async def _smart_type(self, description: str, text: str, incognito: bool = False) -> str:
        page = await self._get_page(incognito=incognito)
        for method, locator in [
            ("placeholder", page.get_by_placeholder(description, exact=False)),
            ("label", page.get_by_label(description, exact=False)),
            ("role", page.get_by_role("textbox")),
        ]:
            try:
                el = locator.first
                await el.clear()
                await el.type(text, delay=50)
                return f"Typed into ({method}): '{description}'"
            except Exception:
                continue
        return f"Could not find input: '{description}'"

    async def _close_browser(self) -> str:
        if self._incog_context:
            try:
                await self._incog_context.close()
            except Exception:
                pass
            self._incog_context = None
            self._incog_page = None
        if self._browser:
            await self._browser.close()
            self._browser = None
            self._context = None
            self._page = None
        if self._playwright:
            await self._playwright.stop()
            self._playwright = None
        return "Browser closed."

# Singleton
_bt = _BrowserThread()
_bt_started = False
_bt_lock = threading.Lock()

def _ensure_started():
    global _bt_started
    with _bt_lock:
        if not _bt_started:
            _bt.start()
            _bt_started = True

def browser_control(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None
) -> str:
    _ensure_started()
    action = (parameters or {}).get("action", "").lower().strip()
    incognito = bool(parameters.get("incognito", False))
    result = "Unknown action."

    try:
        if action == "go_to":
            result = _bt.run(_bt._go_to(parameters.get("url", ""), incognito=incognito))
        elif action == "search":
            result = _bt.run(_bt._search(
                parameters.get("query", ""),
                parameters.get("engine", "google"),
                incognito=incognito
            ))
        elif action == "click":
            result = _bt.run(_bt._click(
                selector=parameters.get("selector"),
                text=parameters.get("text"),
                incognito=incognito
            ))
        elif action == "smart_click":
            result = _bt.run(_bt._smart_click(
                parameters.get("description", ""),
                incognito=incognito
            ))
        elif action == "type":
            result = _bt.run(_bt._type(
                selector=parameters.get("selector"),
                text=parameters.get("text", ""),
                clear_first=parameters.get("clear_first", True),
                incognito=incognito
            ))
        elif action == "scroll":
            result = _bt.run(_bt._scroll(
                direction=parameters.get("direction", "down"),
                amount=parameters.get("amount", 500),
                incognito=incognito
            ))
        elif action == "fill_form":
            result = _bt.run(_bt._fill_form(
                parameters.get("fields", {}),
                incognito=incognito
            ))
        elif action == "smart_type":
            result = _bt.run(_bt._smart_type(
                parameters.get("description", ""),
                parameters.get("text", ""),
                incognito=incognito
            ))
        elif action == "get_text":
            result = _bt.run(_bt._get_text(incognito=incognito))
        elif action == "press":
            result = _bt.run(_bt._press(
                parameters.get("key", "Enter"),
                incognito=incognito
            ))
        elif action == "close":
            result = _bt.run(_bt._close_browser())
        else:
            result = f"Unknown action: {action}"
    except concurrent.futures.TimeoutError:
        result = "Browser action timed out."
    except Exception as e:
        result = f"Browser error: {e}"

    print(f"[Browser] {result[:80]}")
    if player:
        player.write_log(f"[browser] {result[:60]}")
    return result